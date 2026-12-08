# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
Tests for ``task_convert`` (plan 5.6.8): the old node-config format rewritten to the current one.

Two layers. The rule tests use a synthetic chunker-like schema and legacy
block so each rule is pinned on its own. The corpus tests run the real
engine's definitions over every ``.pipe`` in the repository and assert the
round-trip property the plan asks for: for every old-shape component the
flattened view the node reads is the same before and after, the result
resolves, and converting a second time changes nothing.
"""

import copy
import importlib.util
import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import rocketlib
from rocketlib import resolveConfig

from ai.common import node_config
from ai.modules.task import task_convert
from ai.modules.task.task_convert import PROFILE_METADATA, convert_pipeline

# ============================================================================
# A synthetic node: the chunker's shape plus one hoisted leaf, a constant and an array
# ============================================================================

SCHEMA = {
    'capabilities': 0,
    'params': [],
    'properties': [
        {
            'name': 'strategy',
            'path': 'strategy',
            'type': 'string',
            'default': 'sentence',
            'enum': {
                'sentence': {
                    'properties': [
                        {'name': 'chunk_size', 'path': 'sentence.chunk_size', 'type': 'integer', 'default': 1000},
                        {'name': 'chunk_overlap', 'path': 'sentence.chunk_overlap', 'type': 'integer', 'default': 200},
                        {'name': 'label', 'path': 'label', 'type': 'string', 'default': 'chunks'},
                    ]
                },
                'token': {
                    'properties': [
                        {'name': 'chunk_size', 'path': 'token.chunk_size', 'type': 'integer', 'default': 512},
                        {'name': 'chunk_overlap', 'path': 'token.chunk_overlap', 'type': 'integer', 'default': 50},
                        {
                            'name': 'encoding_name',
                            'path': 'token.encoding_name',
                            'type': 'string',
                            'default': 'cl100k_base',
                        },
                        {'name': 'label', 'path': 'label', 'type': 'string', 'default': 'chunks'},
                    ]
                },
            },
        },
        {'name': 'type', 'path': 'type', 'type': 'constant', 'default': 'chunker'},
        {'name': 'tags', 'path': 'tags', 'type': 'array', 'item': {'name': 'tag', 'type': 'string'}, 'default': []},
        {'name': 'limit', 'path': 'limit', 'type': 'integer', 'default': 10, 'maximum': 20},
    ],
}

LEGACY = {
    'selector': 'profile',
    'default': 'sentence',
    'profiles': {
        'sentence': {'title': 'Sentence', 'strategy': 'sentence', 'chunk_size': 1000, 'chunk_overlap': 200},
        'token': {
            'title': 'Token',
            'strategy': 'token',
            'chunk_size': 512,
            'chunk_overlap': 50,
            'encoding_name': 'cl100k_base',
        },
        'legacy_fast': {'title': 'Fast', 'strategy': 'token', 'chunk_size': 256, 'deprecated': True},
    },
    'dropped': ['parameters', 'provider'],
    'renamed': {'tag_list': 'tags', 'fast': {'to': 'strategy', 'values': {'true': 'token', 'false': 'sentence'}}},
}

RAW = {'title': 'Text Chunker', 'legacy': LEGACY}


def lookup(provider):
    if provider == 'chunker':
        return SCHEMA, RAW
    if provider == 'plain':
        return {'capabilities': 0, 'params': [], 'properties': [{'name': 'x', 'path': 'x', 'type': 'string'}]}, {
            'title': 'Plain'
        }
    return None, None


def pipe(config, provider='chunker', **extra):
    component = {'id': 'chunker_1', 'provider': provider, 'name': 'Chunker', 'config': config}
    component.update(extra)
    return {'name': 'Test', 'project_id': 'test', 'components': [component]}


def convert(config, **extra):
    return convert_pipeline(pipe(config, **extra), lookup)


def config_of(result):
    return result.pipeline['components'][0]['config']


# ============================================================================
# Pipeline-level rules
# ============================================================================


OLD = {'profile': 'token', 'token': {'chunk_size': 400}}


def test_a_converted_pipeline_is_named_from_its_project_id_when_it_has_no_name():
    result = convert_pipeline(
        {'project_id': 'docBrain', 'components': [{'id': 'c1', 'provider': 'chunker', 'name': 'C', 'config': OLD}]},
        lookup,
    )
    assert result.touched and result.pipeline['name'] == 'docBrain'
    assert any('had no name' in w['message'] for w in result.warnings)


GUID = 'f1ca1b37-1234-4abc-9def-1234abcd1234'


def _nameless(project_id):
    """An old-shape pipeline with no name and the given ``project_id``."""
    return {'project_id': project_id, 'components': [{'id': 'c1', 'provider': 'chunker', 'name': 'C', 'config': OLD}]}


def test_a_converted_pipeline_with_a_guid_id_is_named_from_the_hint():
    """The IDE's file name names an old GUID pipe; the GUID never becomes its name."""
    result = convert_pipeline(_nameless(GUID), lookup, name_hint='  invoice-intake ')
    assert result.touched and result.pipeline['name'] == 'invoice-intake'
    assert any("named it 'invoice-intake'" in w['message'] for w in result.warnings)


def test_a_converted_pipeline_with_a_guid_id_and_no_hint_is_named_pipeline():
    result = convert_pipeline(_nameless(GUID), lookup)
    assert result.pipeline['name'] == 'Pipeline'


def test_the_hint_names_a_pipeline_whose_id_is_not_a_guid_too():
    """The file name is the author's own label for the file, so it comes first."""
    result = convert_pipeline(_nameless('docBrain'), lookup, name_hint='Doc Brain')
    assert result.pipeline['name'] == 'Doc Brain'


def test_a_named_pipeline_keeps_its_name_whatever_the_hint():
    pipeline = {**_nameless(GUID), 'name': 'Invoices'}
    result = convert_pipeline(pipeline, lookup, name_hint='other')
    assert result.touched and result.pipeline['name'] == 'Invoices'


def test_a_current_nameless_pipeline_is_not_named_from_the_hint():
    """A pipeline the converter did not rewrite is never rewritten for its name."""
    pipeline = {'project_id': GUID, 'components': [{'id': 'c1', 'provider': 'chunker', 'name': 'C', 'config': {}}]}
    result = convert_pipeline(pipeline, lookup, name_hint='invoice-intake')
    assert not result.touched and 'name' not in result.pipeline


@pytest.mark.parametrize(
    'hint, project_id, expected',
    [
        ('report', 'docBrain', 'report'),
        (None, 'docBrain', 'docBrain'),
        ('', 'docBrain', 'docBrain'),
        ('   ', 'docBrain', 'docBrain'),
        (GUID, 'docBrain', 'docBrain'),
        (GUID.upper(), GUID, 'Pipeline'),
        (None, GUID, 'Pipeline'),
        (None, None, 'Pipeline'),
        (7, 12, 'Pipeline'),
        ('a-guid-shaped-but-not-hex', GUID, 'a-guid-shaped-but-not-hex'),
    ],
)
def test_pipeline_name_for_takes_the_first_candidate_that_is_a_name(hint, project_id, expected):
    assert task_convert.pipeline_name_for(hint, project_id) == expected


def test_a_converted_component_is_named_from_the_node_title_when_it_has_no_name():
    result = convert_pipeline({'name': 'T', 'components': [{'id': 'c1', 'provider': 'chunker', 'config': OLD}]}, lookup)
    assert result.pipeline['components'][0]['name'] == 'Text Chunker'
    assert any(w.get('id') == 'c1' and 'named it' in w['message'] for w in result.warnings)


def test_a_current_pipeline_is_not_rewritten_for_a_missing_name_but_warned():
    result = convert_pipeline(
        {'project_id': 'p', 'components': [{'id': 'c1', 'provider': 'chunker', 'config': {}}]}, lookup
    )
    assert not result.touched and 'name' not in result.pipeline and 'name' not in result.pipeline['components'][0]
    assert {w['message'] for w in result.warnings} == {'the pipeline has no name', 'the component has no name'}


@pytest.mark.parametrize('bad', ['a.b', 'a/b', '', 'with space'])
def test_a_component_id_must_be_one_dot_free_segment(bad):
    result = convert_pipeline({'name': 'T', 'components': [{'id': bad, 'provider': 'plain', 'config': {}}]}, lookup)
    assert result.errors and 'B5' in result.errors[0]['message']


def test_a_deleted_provider_is_an_error_not_a_conversion():
    result = convert_pipeline({'name': 'T', 'components': [{'id': 'a1', 'provider': 'autopipe', 'config': {}}]}, lookup)
    assert result.errors[0]['id'] == 'a1' and 'removed' in result.errors[0]['message']


def test_an_unknown_provider_is_left_to_the_engine():
    """The engine's structural validation names an unknown node; the converter adds no second error."""
    result = convert_pipeline(
        {'name': 'T', 'components': [{'id': 'a1', 'provider': 'nope', 'name': 'n', 'config': {'k': 1}}]}, lookup
    )
    assert not result.errors and not result.touched


def test_the_input_is_never_mutated():
    original = pipe({'profile': 'token', 'token': {'chunk_size': 400}})
    snapshot = copy.deepcopy(original)
    convert_pipeline(original, lookup)
    assert original == snapshot


# ============================================================================
# Detection and idempotency
# ============================================================================


def test_a_new_format_config_is_untouched():
    result = convert({'strategy': 'token', 'token': {'chunk_size': 400}})
    assert not result.touched and not result.errors
    assert config_of(result) == {'strategy': 'token', 'token': {'chunk_size': 400}}


def test_a_node_without_a_legacy_block_is_untouched():
    result = convert({'x': 'kept'}, provider='plain')
    assert not result.touched and config_of(result) == {'x': 'kept'}


def test_converting_twice_changes_nothing():
    first = convert({'profile': 'token', 'token': {'chunk_size': 400, 'encoding_name': 'o200k_base'}, 'parameters': {}})
    again = convert_pipeline(first.pipeline, lookup)
    assert first.touched and not first.errors
    assert not again.touched and not again.errors and again.pipeline == first.pipeline


# ============================================================================
# The shape rules
# ============================================================================


def test_the_profile_block_lands_under_the_branch_and_defaults_are_not_written():
    result = convert(
        {'profile': 'token', 'token': {'chunk_size': 400, 'chunk_overlap': 50, 'encoding_name': 'o200k_base'}}
    )
    assert config_of(result) == {'strategy': 'token', 'token': {'chunk_size': 400, 'encoding_name': 'o200k_base'}}


def test_flat_keys_follow_the_active_profile():
    result = convert({'profile': 'token', 'chunk_size': 400})
    assert config_of(result) == {'strategy': 'token', 'token': {'chunk_size': 400}}


def test_a_missing_profile_key_uses_the_old_default_profile():
    result = convert({'chunk_size': 800})
    assert config_of(result) == {'sentence': {'chunk_size': 800}}


def test_the_selector_is_omitted_when_it_equals_the_new_default():
    result = convert({'profile': 'sentence', 'sentence': {'chunk_size': 800}})
    assert 'strategy' not in config_of(result)


def test_the_top_level_key_wins_over_the_profile_block():
    result = convert({'profile': 'token', 'token': {'chunk_size': 400}, 'chunk_size': 300})
    assert config_of(result)['token']['chunk_size'] == 300


def test_a_hoisted_leaf_lands_at_the_root():
    result = convert({'profile': 'token', 'token': {'label': 'pieces'}})
    assert config_of(result) == {'strategy': 'token', 'label': 'pieces'}


def test_an_inactive_profile_block_that_names_a_branch_is_kept_as_it_is():
    """Plan 5.6.2: the switched-away block survives, unvalidated, so switching back finds it."""
    result = convert({'profile': 'token', 'sentence': {'chunk_size': 9}, 'token': {'chunk_size': 400}})
    assert config_of(result) == {'strategy': 'token', 'sentence': {'chunk_size': 9}, 'token': {'chunk_size': 400}}


def test_an_inactive_profile_block_with_no_branch_is_dropped():
    result = convert({'profile': 'token', 'legacy_fast': {'chunk_size': 9}, 'token': {'chunk_size': 400}})
    assert config_of(result) == {'strategy': 'token', 'token': {'chunk_size': 400}}


def test_dropped_keys_and_the_parameters_stub_go_silently():
    result = convert({'profile': 'token', 'token': {'chunk_size': 400}, 'parameters': {}, 'provider': 'x'})
    assert not result.errors and config_of(result) == {'strategy': 'token', 'token': {'chunk_size': 400}}
    assert not [w for w in result.warnings if 'parameters' in w['message']]


def test_a_current_config_that_still_carries_a_dropped_key_loses_only_that_key():
    """Written before the node dropped a key, it is current: the key goes, with one warning, and nothing is re-derived."""
    config = {'strategy': 'token', 'token': {'chunk_size': 400, 'provider': 'x'}, 'limit': 12, 'provider': 'x'}
    result = convert(config)

    assert not result.errors and result.touched
    # No profile's values are filled in: the branch block and every value stay as written
    assert config_of(result) == {'strategy': 'token', 'token': {'chunk_size': 400}, 'limit': 12}
    assert [w['message'] for w in result.warnings] == [
        'removed token.provider, provider, which chunker no longer takes; the rest of its config is kept as written'
    ]
    again = convert_pipeline(result.pipeline, lookup)
    assert not again.touched and not again.errors and again.pipeline == result.pipeline


def test_a_legacy_config_that_carries_a_dropped_key_still_converts_the_old_way():
    """A profile shape does not resolve without its dropped keys either: the full conversion runs, silently for them."""
    result = convert({'profile': 'token', 'token': {'chunk_size': 400, 'encoding_name': 'o200k_base'}, 'provider': 'x'})

    assert not result.errors and result.touched
    assert config_of(result) == {'strategy': 'token', 'token': {'chunk_size': 400, 'encoding_name': 'o200k_base'}}
    assert not [w for w in result.warnings if w['message'].startswith('removed ')]


def test_a_renamed_key_moves_to_its_new_leaf():
    result = convert({'profile': 'token', 'tag_list': ['a', 'b']})
    assert config_of(result)['tags'] == ['a', 'b']


def test_a_boolean_rename_chooses_the_branch_by_its_value_map():
    # No old `profile` key: the old merge applied the default profile (sentence,
    # chunk_overlap 200) under the user's keys, so the node read 200; the
    # converter writes it because the token branch defaults to 50
    result = convert({'fast': True, 'chunk_size': 400})
    assert config_of(result) == {'strategy': 'token', 'token': {'chunk_size': 400, 'chunk_overlap': 200}}


def test_a_selector_value_of_the_wrong_type_is_an_error_not_a_crash():
    result = convert({'profile': 'sentence', 'strategy': ['token']})
    assert [e['message'] for e in result.errors] == [
        "strategy=['token'] is not one of ['sentence', 'token'] of chunker"
    ]


def test_a_selector_value_that_contradicts_the_other_keys_is_an_error():
    result = convert({'profile': 'sentence', 'strategy': 'token', 'fast': False})
    assert any('contradicts' in e['message'] for e in result.errors)


def test_a_constant_marker_is_kept_and_a_stale_override_is_dropped_with_a_warning():
    kept = convert({'profile': 'token', 'type': 'chunker'})
    assert config_of(kept)['type'] == 'chunker'
    stale = convert({'profile': 'token', 'type': 'other'})
    assert 'type' not in config_of(stale) and any('fixed by the node' in w['message'] for w in stale.warnings)


def test_empty_strings_are_omitted():
    result = convert({'profile': 'token', 'token': {'encoding_name': ''}})
    assert config_of(result) == {'strategy': 'token'}


def test_values_are_clamped_with_a_warning_and_whole_floats_become_integers():
    clamped = convert({'profile': 'token', 'limit': 99})
    assert config_of(clamped)['limit'] == 20 and any('clamped' in w['message'] for w in clamped.warnings)
    whole = convert({'profile': 'token', 'limit': 15.0})
    assert config_of(whole)['limit'] == 15 and isinstance(config_of(whole)['limit'], int)


@pytest.mark.parametrize(
    'stored, expected',
    [
        # Unchanged by the whole-float rule: the old-shape conversion clamps any number past a bound, a float that is
        # not whole on an integer leaf included, and leaves NaN and in-range values as they are
        (99, 20),
        (25.5, 20),
        (12.5, 12.5),
        (15.0, 15),
        # The whole-float rule too: a whole float past a bound is clamped as the int it names (before: left as 30.0,
        # which the resolver refused)
        (30.0, 20),
    ],
)
def test_the_old_shape_conversion_clamps_every_numeric_leaf_as_before(stored, expected):
    result = convert({'profile': 'token', 'limit': stored})
    if expected == 12.5:
        # in range and not whole: not clamped; the resolver refuses it
        assert not any('clamped' in w['message'] for w in result.warnings)
        return
    assert config_of(result)['limit'] == expected and type(config_of(result)['limit']) is int
    assert any('clamped' in w['message'] for w in result.warnings) is (stored != expected)


def test_a_value_of_the_wrong_type_is_never_guessed_at():
    """A string where the schema wants a list stays what it is; the resolver names it."""
    result = convert({'profile': 'token', 'tags': 'a, b'})
    assert result.errors and 'does not resolve' in result.errors[0]['message']


def test_a_retired_profile_takes_the_branch_its_values_name():
    result = convert({'profile': 'legacy_fast', 'legacy_fast': {'chunk_size': 128}})
    assert config_of(result) == {'strategy': 'token', 'token': {'chunk_size': 128}}


def test_an_unknown_profile_is_an_error():
    result = convert({'profile': 'nope'})
    assert result.errors and "'nope'" in result.errors[0]['message']


def test_an_unknown_key_is_an_error_naming_it_and_the_component_keeps_its_config():
    config = {'profile': 'token', 'token': {'chunk_size': 400}, 'mystery': 1}
    result = convert(config)
    assert result.errors[0]['id'] == 'chunker_1' and "'mystery'" in result.errors[0]['message']
    assert config_of(result) == config


def test_a_key_of_another_branch_is_kept_under_that_branch():
    result = convert({'profile': 'sentence', 'encoding_name': 'o200k_base'})
    assert config_of(result) == {'token': {'encoding_name': 'o200k_base'}}


def test_the_users_own_selector_value_chooses_the_branch_without_an_old_profile():
    result = convert({'strategy': 'token', 'chunk_size': 400, 'parameters': {}})
    assert config_of(result) == {'strategy': 'token', 'token': {'chunk_size': 400, 'chunk_overlap': 200}}


def test_the_result_resolves_like_the_node_reads_it():
    result = convert({'profile': 'token', 'token': {'chunk_size': 400}})
    view = resolveConfig(SCHEMA, config_of(result))
    assert view.strategy == 'token' and view.chunk_size == 400 and view.chunk_overlap == 50


# ============================================================================
# The corpus: every .pipe in the repository against the real definitions
# ============================================================================

# packages/ai/tests/ai/modules/task/<this file>: six parents up is the repository root
REPO = Path(__file__).resolve().parents[6]


def _repo_pipes():
    """Every tracked .pipe in the repository; empty when git is unavailable (the corpus test then skips visibly)."""
    try:
        listed = subprocess.run(['git', '-C', str(REPO), 'ls-files', '*.pipe'], capture_output=True, text=True)
    except OSError:
        return []
    if listed.returncode != 0:
        return []
    return [REPO / line.strip() for line in listed.stdout.splitlines() if line.strip()]


CORPUS = _repo_pipes() or [
    pytest.param(None, id='no-corpus', marks=pytest.mark.skip(reason='git ls-files found no .pipe'))
]


def _old_shape(component, legacy):
    config = component.get('config') or {}
    profiles = legacy.get('profiles') or {}
    return 'profile' in config or any(isinstance(config.get(p), dict) for p in profiles)


@pytest.mark.skipif(rocketlib.getServiceSchema('chunker') is None, reason='the engine definitions are not loaded')
@pytest.mark.parametrize('path', CORPUS, ids=lambda p: str(p.relative_to(REPO)) if p else 'none')
def test_every_repository_pipe_round_trips(path):
    """Old-shape components read the same after conversion; the result resolves and is stable."""
    with open(path, encoding='utf-8') as fh:
        doc = json.load(fh)
    pipeline = doc.get('pipeline', doc)
    result = convert_pipeline(pipeline)
    # The example files carry a few genuine defects (a profile that never
    # existed, a hand-added key, a credential that is required now); those are
    # the converter's errors, and a component with an error keeps its config
    errored = {e.get('id') for e in result.errors}
    converted = {c['id']: c for c in result.pipeline['components'] if isinstance(c, dict)}
    for component in pipeline.get('components', []):
        if not isinstance(component, dict) or component.get('id') in errored:
            continue
        raw = rocketlib.getServiceDefinition(component.get('provider')) or {}
        legacy = raw.get('legacy')
        if not legacy or not _old_shape(component, legacy):
            continue
        config = component.get('config') or {}
        profiles = legacy.get('profiles') or {}
        profile = config.get('profile', legacy.get('default'))
        old = {k: v for k, v in (profiles.get(profile) or {}).items() if k not in PROFILE_METADATA}
        if isinstance(config.get(profile), dict):
            old.update(config[profile])
        old.update(
            {
                k: v
                for k, v in config.items()
                if k != 'profile' and not (k in profiles and isinstance(v, dict)) and v is not None
            }
        )
        schema = rocketlib.getServiceSchema(component['provider'])
        view = resolveConfig(schema, converted[component['id']].get('config') or {})
        skip = set(legacy.get('dropped') or []) | set(legacy.get('renamed') or {}) | set(legacy.get('credential') or {})
        skip |= task_convert.OLD_EDITOR_STAMPS | task_convert.COMBO_BLOCKS | task_convert.OWNED_KEYS
        for key, value in old.items():
            short = key.split('.')[-1]
            if (
                f'{profile}.{key}' in skip
                or key in skip
                or short in skip
                or value in ('', None)
                or isinstance(value, dict)
            ):
                continue
            if short in view:
                assert view[short] == value or str(view[short]) == str(value), f'{component["id"]}.{key}'
    again = convert_pipeline(result.pipeline)
    assert again.errors == result.errors
    if not result.errors:
        assert not again.touched and again.pipeline == result.pipeline


@pytest.mark.skipif(rocketlib.getServiceSchema('chunker') is None, reason='the engine definitions are not loaded')
def test_the_repository_examples_convert_with_only_the_known_defects():
    """The example files' remaining errors are the ones the plan records, nothing else."""
    allowed = ('is not one of the old profiles', 'has no place', 'is required')
    unexpected = []
    for path in _repo_pipes():
        with open(path, encoding='utf-8') as fh:
            doc = json.load(fh)
        result = convert_pipeline(doc.get('pipeline', doc))
        unexpected += [(path.name, e['message']) for e in result.errors if not any(a in e['message'] for a in allowed)]
    assert unexpected == []


# ============================================================================
# The cases CodeRabbit raised on PR 3307, pinned on the real definitions
# ============================================================================


def _one(provider, config):
    pipeline = {
        'name': 'T',
        'project_id': 't',
        'components': [{'id': 'c1', 'provider': provider, 'name': 'C', 'config': config}],
    }
    result = convert_pipeline(pipeline)
    return result, result.pipeline['components'][0]['config']


def _view(provider, config):
    return dict(resolveConfig(rocketlib.getServiceSchema(provider), config))


engine = pytest.mark.skipif(
    rocketlib.getServiceSchema('chunker') is None, reason='the engine definitions are not loaded'
)


@engine
def test_an_explicit_model_wins_over_the_profile_map():
    # audio_transcribe: profileMap default->base, but the user wrote model=small
    result, config = _one('audio_transcribe', {'profile': 'default', 'model': 'small'})
    assert not result.errors and _view('audio_transcribe', config)['model'] == 'small'


@engine
def test_a_selector_value_that_is_no_branch_is_refused_not_replaced():
    result, _ = _one('audio_transcribe', {'profile': 'default', 'model': 'large'})
    assert [e['message'] for e in result.errors] == [
        "model='large' is not one of ['base', 'large-v3', 'medium', 'small', 'tiny'] of audio_transcribe"
    ]


@engine
def test_a_profiles_values_that_differ_from_the_new_defaults_are_carried():
    # context_optimizer ci_tiny -> manual: the budget percentages and the token cap come from the profile
    result, config = _one('context_optimizer', {'profile': 'ci_tiny'})
    view = _view('context_optimizer', config)
    assert not result.errors and view['mode'] == 'manual'
    assert (
        view['max_context_tokens'],
        view['document_budget_pct'],
        view['history_budget_pct'],
        view['query_budget_pct'],
    ) == (
        112,
        35,
        35,
        20,
    )


@engine
def test_the_landing_ai_profile_schema_file_is_carried():
    result, config = _one('landing_ai_extract', {'profile': 'default', 'api_key': 'k'})
    assert not result.errors and _view('landing_ai_extract', config)['schema_file'].startswith('{"type":"object"')


@engine
def test_the_memory_persistent_custom_profile_keeps_its_no_expiry_ttl():
    result, config = _one('memory_persistent', {'profile': 'custom', 'custom': {'redis_host': 'r'}})
    view = _view('memory_persistent', config)
    assert not result.errors and view['backend'] == 'redis' and view['session_ttl_hours'] == 0
    assert config == {'backend': 'redis', 'redis': {'redis_host': 'r', 'session_ttl_hours': 0}}


@engine
def test_the_mcp_client_profile_server_name_is_carried_and_an_explicit_one_wins():
    result, config = _one('mcp_client', {'profile': 'RocketRide'})
    assert not result.errors and _view('mcp_client', config)['serverName'] == 'RocketRide'
    result, config = _one('mcp_client', {'profile': 'RocketRide', 'serverName': 'mine'})
    assert not result.errors and _view('mcp_client', config)['serverName'] == 'mine'


@engine
def test_a_profile_qualified_dropped_key_goes_from_a_current_branch_block_and_nothing_else_changes():
    # scan_cropper's selector is still "profile": the config is current but for album.tune, which goes alone
    result, config = _one('scan_cropper', {'profile': 'album', 'album': {'tune': 3}})
    assert not result.errors and config == {'profile': 'album', 'album': {}}
    assert [w['message'] for w in result.warnings] == [
        'removed album.tune, which scan_cropper no longer takes; the rest of its config is kept as written'
    ]


#: A v3 LLM config: a custom model with its own windows, and the key the node took then.
V3_CUSTOM = {'model': 'custom', 'custom': {'customModel': 'my-model', 'modelTotalTokens': 8192}, 'apikey': 'k'}


@engine
@pytest.mark.parametrize(
    'provider, config',
    [
        ('llm_openai', V3_CUSTOM),
        ('llm_openai', {'model': 'gpt-5.4', 'temperature': 0.3, 'apikey': '${ROCKETRIDE_OPENAI_KEY}'}),
        ('llm_anthropic', V3_CUSTOM),
        ('llm_anthropic', {'model': 'claude-opus-4-6', 'extendedThinking': True, 'apikey': 'sk-ant-k'}),
    ],
    ids=['openai-custom', 'openai-catalog', 'anthropic-custom', 'anthropic-catalog'],
)
def test_a_v3_llm_config_keeps_every_value_and_loses_only_its_key(provider, config):
    """The key is the node's connection's now; the model, a custom block and its windows stay as written."""
    result, converted = _one(provider, config)

    kept = {key: value for key, value in config.items() if key != 'apikey'}
    assert not result.errors and result.touched
    assert converted == kept
    assert [w['message'] for w in result.warnings] == [
        f'removed apikey, which {provider} no longer takes; the rest of its config is kept as written'
    ]
    view = _view(provider, converted)
    if config['model'] == 'custom':
        assert (view['customModel'], view['modelTotalTokens']) == ('my-model', 8192)


@engine
def test_the_nested_and_the_dotted_old_auth_group_convert_the_same():
    nested, config_nested = _one('opensearch', {'auth': {'enabled': True, 'username': 'u', 'password': 'p'}})
    dotted, config_dotted = _one('opensearch', {'auth.enabled': True, 'auth.username': 'u', 'auth.password': 'p'})
    assert not nested.errors and not dotted.errors and nested.touched and dotted.touched
    assert config_nested == config_dotted == {'basic': {'username': 'u', 'password': 'p'}}
    assert _view('opensearch', config_nested)['auth'] == 'basic'
    off, config_off = _one('opensearch', {'auth': {'enabled': False}})
    assert not off.errors and _view('opensearch', config_off)['auth'] == 'none'


@engine
def test_a_nested_selectors_branch_leaves_convert_to_that_branch():
    # tool_n8n: `webhookAuth` is a second selector; webhookToken lives under bearer and under jwt
    result, config = _one('tool_n8n', {'profile': 'default', 'webhookAuth': 'bearer', 'webhookToken': 't'})
    assert not result.errors and config == {'webhookAuth': 'bearer', 'bearer': {'webhookToken': 't'}}
    result, config = _one('tool_n8n', {'profile': 'default', 'default': {'webhookAuth': 'jwt', 'webhookToken': 't'}})
    assert not result.errors and config == {'webhookAuth': 'jwt', 'jwt': {'webhookToken': 't'}}
    assert _view('tool_n8n', config)['webhookToken'] == 't'


@engine
def test_an_open_group_is_placed_whole_and_judged_by_the_resolver():
    # The tools endpoint's `parameters` group declares no members; the converter
    # keeps the object as one value and the node's resolver has the last word
    result, config = _one('tools', {'profile': 'default', 'parameters': {}})
    assert not result.errors and config == {}
    result, config = _one('tools', {'profile': 'default', 'parameters': {'query': {'type': 'string'}}})
    assert [e['message'] for e in result.errors] == [
        'the converted config of tools does not resolve: unknown config key "parameters.query"'
    ]


# =============================================================================
# legacy.refuse (E3a): an endpoint the node no longer reaches is refused, never re-aimed
# =============================================================================

#: The node's own message, which a refused pipe shows as written.
REFUSED = (
    "this node now reaches only Example's API; for your own server use the OpenAI-compatible node "
    'with an OpenAI-compatible connection'
)

#: A provider LLM after E3a: a model, the key and its endpoint dropped, its self-hosted profile refused.
PROVIDER_SCHEMA = {
    'capabilities': 0,
    'params': [],
    'properties': [{'name': 'model', 'path': 'model', 'type': 'string'}],
}
PROVIDER_LEGACY = {
    'selector': 'profile',
    'default': 'api',
    'profiles': {'api': {'title': 'Example API'}, 'local': {'title': 'Local server'}},
    'dropped': ['apikey', 'serverbase'],
    'refuse': [
        {'key': 'serverbase', 'notIn': ['https://api.example.com/v1'], 'message': REFUSED},
        {'key': 'profile', 'in': ['local'], 'message': REFUSED},
    ],
}


def _provider(config, **legacy):
    """Convert one provider-LLM component and return (result, its config as it stands); ``legacy`` overrides members."""

    def lookup_provider(provider):
        return (
            (PROVIDER_SCHEMA, {'title': 'Example', 'legacy': {**PROVIDER_LEGACY, **legacy}})
            if provider == 'llm_example'
            else (None, None)
        )

    result = convert_pipeline(pipe(config, provider='llm_example'), lookup_provider)
    return result, result.pipeline['components'][0]['config']


def test_an_absent_value_judges_only_a_config_saved_before_the_conversion():
    # A key whose default is gone (tool_gcs's authType defaulting to ADC): a pipe saved before the
    # conversion that stored none ran on the default and is refused once; a current config, which holds
    # no such key either, is never judged by it
    rules = {
        'dropped': ['apikey', 'serverbase', 'authType'],
        'refuse': [{'key': 'authType', 'in': ['adc'], 'absent': 'adc', 'message': REFUSED}],
    }
    # Old (its profile marks it), no authType: refused, once
    result, _ = _provider({'profile': 'api', 'api': {'model': 'm'}}, **rules)
    assert [e['message'] for e in result.errors] == [REFUSED]
    # Current but still holding a dropped key, no authType: saved before the conversion too, refused
    result, _ = _provider({'model': 'm', 'apikey': 'k'}, **rules)
    assert [e['message'] for e in result.errors] == [REFUSED]
    # Old, with an authType the rule does not refuse: the absent value does not apply
    result, _ = _provider({'profile': 'api', 'api': {'model': 'm', 'authType': 'service_account'}}, **rules)
    assert REFUSED not in [e['message'] for e in result.errors]
    # Current, no authType: never refused
    result, _ = _provider({'model': 'm'}, **rules)
    assert result.errors == []


def test_a_custom_server_url_is_refused_with_the_nodes_message_and_never_dropped_onto_the_provider():
    config = {'model': 'm', 'apikey': 'k', 'serverbase': 'http://localhost:8000/v1'}
    result, kept = _provider(config)
    assert [e['message'] for e in result.errors] == [REFUSED]
    # Nothing was dropped or rewritten: the pipe stays as saved, refused
    assert kept == config and not result.touched


def test_the_providers_own_endpoint_is_not_refused_however_it_is_written():
    for serverbase in (
        'https://api.example.com/v1',
        'HTTPS://API.EXAMPLE.COM/v1/',
        '  https://api.example.com/v1  ',
        '',
    ):
        result, kept = _provider({'model': 'm', 'apikey': 'k', 'serverbase': serverbase})
        assert not result.errors, serverbase
        # Current but for the dropped keys: they go, with the usual warning
        assert kept == {'model': 'm'}


#: A provider whose every deployment has its own host: its domain, never a list of URLs.
HOSTED_REFUSE = [{'key': 'serverbase', 'hostNotUnder': ['example-serving.com'], 'message': REFUSED}]


def test_a_url_on_the_providers_domain_or_under_it_is_not_refused_however_it_is_written():
    for serverbase in (
        'https://api.example-serving.com/v1',
        'https://My-Deploy.Example-Serving.com/v1/',
        'https://a.b.c.example-serving.com.',
        'https://example-serving.com',
        'http://x.example-serving.com:443/v1',
        '',
    ):
        result, kept = _provider({'model': 'm', 'apikey': 'k', 'serverbase': serverbase}, refuse=HOSTED_REFUSE)
        assert not result.errors, serverbase
        assert kept == {'model': 'm'}


def test_a_url_off_the_providers_domain_is_refused_and_left_as_saved():
    for serverbase in (
        'http://localhost:8000/v1',
        'https://evil-example-serving.com/v1',
        'https://example-serving.com.evil.io/v1',
        'https://user@evil.io/?h=x.example-serving.com',
        '${GMI_URL}',
        'example-serving.com',
        'https://[unclosed',
    ):
        config = {'model': 'm', 'apikey': 'k', 'serverbase': serverbase}
        result, kept = _provider(config, refuse=HOSTED_REFUSE)
        assert [e['message'] for e in result.errors] == [REFUSED], serverbase
        assert kept == config and not result.touched


#: Hosts that only look under the provider's domain: the domain in the userinfo, an IP literal,
#: a backslash (urlsplit keeps it in the host, where a browser-style parser ends the host at it),
#: a percent-encoded slash.
LOOK_ALIKE_HOSTS = [
    'https://example-serving.com@evil.io/v1',
    'https://x.example-serving.com:pw@evil.io',
    'https://10.0.0.1/v1',
    'https://[::1]/v1',
    'https://evil.io\\x.example-serving.com/v1',
    'https://x.example-serving.com\\@evil.io/v1',
    'https://evil.io%2f.example-serving.com/v1',
]


@pytest.mark.parametrize('serverbase', LOOK_ALIKE_HOSTS)
def test_a_host_that_only_looks_under_the_providers_domain_is_refused_and_left_as_saved(serverbase):
    assert not task_convert._host_under(task_convert._endpoint_text(serverbase), ['example-serving.com'])
    config = {'model': 'm', 'apikey': 'k', 'serverbase': serverbase}
    result, kept = _provider(config, refuse=HOSTED_REFUSE)
    assert [e['message'] for e in result.errors] == [REFUSED]
    assert kept == config and not result.touched


@pytest.mark.parametrize(
    'serverbase', ['https://user:pw@x.example-serving.com/v1', 'https://my_deploy.example-serving.com/v1']
)
def test_userinfo_or_an_underscore_on_the_providers_own_host_is_not_refused(serverbase):
    assert task_convert._host_under(task_convert._endpoint_text(serverbase), ['example-serving.com'])
    result, kept = _provider({'model': 'm', 'apikey': 'k', 'serverbase': serverbase}, refuse=HOSTED_REFUSE)
    assert not result.errors and kept == {'model': 'm'}


# =============================================================================
# An inactive old block that names a new branch: what the node no longer takes goes (M3)
# =============================================================================

#: A provider LLM after E3a whose model selector has a ``custom`` branch, as the
#: old ``custom`` profile is named: an old block of that name left by an earlier
#: selection lands under the branch.
BRANCHED_SCHEMA = {
    'capabilities': 0,
    'params': [],
    'properties': [
        {
            'name': 'model',
            'path': 'model',
            'type': 'string',
            'default': 'm-1',
            'enum': {
                'm-1': {'properties': []},
                'custom': {
                    'properties': [
                        {'name': 'customModel', 'path': 'custom.customModel', 'type': 'string', 'required': True},
                        {
                            'name': 'modelTotalTokens',
                            'path': 'custom.modelTotalTokens',
                            'type': 'number',
                            'default': 4096,
                        },
                    ]
                },
            },
        }
    ],
}
BRANCHED_LEGACY = {
    'selector': 'profile',
    'default': 'api-1',
    'profiles': {'api-1': {'title': 'M1', 'model': 'm-1'}, 'custom': {'title': 'Custom', 'model': ''}},
    'dropped': ['apikey', 'serverbase'],
    'renamed': {'custom.model': 'customModel'},
    'refuse': [{'key': 'serverbase', 'notIn': ['https://api.example.com/v1'], 'message': REFUSED}],
}

#: A key stored in an old block, which must never reach the converted pipe.
SECRET = 'sk-REAL-inactive-block'


def _branched(config):
    """Convert one branched provider-LLM component: (result, its config as it stands)."""

    def lookup_branched(provider):
        return (
            (BRANCHED_SCHEMA, {'title': 'Example', 'legacy': BRANCHED_LEGACY})
            if provider == 'llm_example'
            else (None, None)
        )

    result = convert_pipeline(pipe(config, provider='llm_example'), lookup_branched)
    return result, result.pipeline['components'][0]['config']


def test_an_inactive_old_block_loses_its_key_and_url_and_is_never_refused():
    # The pipe once ran the Custom profile on a local server with a pasted key, then
    # switched to M1: the block stays, its model renamed, its key and URL gone, one warning
    config = {
        'profile': 'api-1',
        'custom': {
            'model': 'my-model',
            'apikey': SECRET,
            'serverbase': 'http://localhost:8000/v1',
            'modelTotalTokens': 8192,
        },
    }
    result, kept = _branched(config)
    assert not result.errors
    assert kept == {'custom': {'customModel': 'my-model', 'modelTotalTokens': 8192}}
    assert [w['message'] for w in result.warnings] == [
        'removed custom.apikey, custom.serverbase from the settings of a profile the pipe does not select '
        '(llm_example keeps no such setting there)'
    ]
    assert SECRET not in json.dumps(result.as_body())


def test_a_key_an_inactive_block_has_no_place_for_goes_with_the_warning_and_never_fails_the_pipe():
    # The resolver rejects an unknown key under any branch: kept, it would fail the pipe over a block it never reads
    result, kept = _branched({'profile': 'api-1', 'custom': {'model': 'my-model', 'stray': 1, 'apikey': SECRET}})
    assert not result.errors
    assert kept == {'custom': {'customModel': 'my-model'}}
    assert [w['message'] for w in result.warnings] == [
        'removed custom.stray, custom.apikey from the settings of a profile the pipe does not select '
        '(llm_example keeps no such setting there)'
    ]


def test_an_inactive_block_of_known_keys_is_kept_as_it_is_without_a_warning():
    result, kept = _branched({'profile': 'api-1', 'custom': {'customModel': 'mine', 'title': 'Custom'}})
    assert not result.errors and not result.warnings
    assert kept == {'custom': {'customModel': 'mine'}}


def test_the_active_blocks_foreign_url_is_still_refused_whatever_an_inactive_block_holds():
    active = {'profile': 'custom', 'custom': {'model': 'my-model', 'serverbase': 'http://localhost:8000/v1'}}
    result, kept = _branched(active)
    assert [e['message'] for e in result.errors] == [REFUSED]
    assert kept == active and not result.touched

    # A foreign URL at the root takes effect under any profile, beside an inactive block
    root = {'profile': 'api-1', 'serverbase': 'http://localhost:8000/v1', 'custom': {'apikey': SECRET}}
    result, kept = _branched(root)
    assert [e['message'] for e in result.errors] == [REFUSED]
    assert kept == root


def test_a_current_config_loses_a_key_left_in_an_unselected_branch_with_the_usual_warning():
    result, kept = _branched({'model': 'm-1', 'custom': {'customModel': 'mine', 'apikey': SECRET}})
    assert not result.errors
    assert kept == {'model': 'm-1', 'custom': {'customModel': 'mine'}}
    assert [w['message'] for w in result.warnings] == [
        'removed custom.apikey, which llm_example no longer takes; the rest of its config is kept as written'
    ]


def test_a_self_hosted_profile_is_refused_in_an_old_config_too():
    result, _ = _provider({'profile': 'local', 'local': {'model': 'm'}})
    assert [e['message'] for e in result.errors] == [REFUSED]


def test_a_custom_url_inside_a_profile_block_is_refused():
    result, _ = _provider({'profile': 'api', 'api': {'model': 'm', 'serverbase': 'https://my-proxy.internal/v1'}})
    assert [e['message'] for e in result.errors] == [REFUSED]


def test_a_malformed_rule_is_skipped_and_never_breaks_the_conversion():
    # A refuse block or a value list that is not a list is skipped, as every other malformed
    # rule is (CI's well-formed check catches a shipped one): it never raises out of the
    # conversion, and a string is never read a character at a time
    config = {'model': 'm', 'apikey': 'k', 'serverbase': 'http://localhost:8000/v1'}
    for refuse in (
        7,
        {'key': 'serverbase', 'notIn': ['https://api.example.com/v1'], 'message': REFUSED},
        [{'key': 'serverbase', 'notIn': 7, 'message': REFUSED}],
        [{'key': 'serverbase', 'notIn': None, 'message': REFUSED}],
        [{'key': 'serverbase', 'notIn': 'https://api.example.com/v1', 'message': REFUSED}],
        [{'key': 'serverbase', 'in': 'http://localhost:8000/v1', 'message': REFUSED}],
    ):
        result, kept = _provider(config, refuse=refuse)
        assert not result.errors, refuse
        assert kept == {'model': 'm'}, refuse

    # A well-formed rule beside a malformed one still refuses
    result, kept = _provider(
        config,
        refuse=[
            {'key': 'serverbase', 'notIn': 7, 'message': 'malformed'},
            {'key': 'serverbase', 'notIn': ['https://api.example.com/v1'], 'message': REFUSED},
        ],
    )
    assert [e['message'] for e in result.errors] == [REFUSED]
    assert kept == config


def test_a_dropped_value_that_said_where_requests_went_is_named_in_either_shape():
    # A region (or a server URL) the node drops is reported with the value it held, so the
    # person who picks the node's connection picks one for that place: never dropped silently
    rules = {
        'dropped': ['apikey', 'serverbase', 'region'],
        'warn': [{'key': 'region', 'message': 'this pipe used region {value}: choose a connection for that region'}],
    }

    # A current config: the key goes with the usual warning, and its value is named
    result, kept = _provider({'model': 'm', 'region': ' cn '}, **rules)
    assert not result.errors and kept == {'model': 'm'}
    assert 'this pipe used region cn: choose a connection for that region' in [w['message'] for w in result.warnings]

    # An old config, whose dropped keys otherwise go without a word
    result, _ = _provider({'profile': 'api', 'api': {'model': 'm', 'region': 'intl'}}, **rules)
    assert not result.errors
    assert 'this pipe used region intl: choose a connection for that region' in [w['message'] for w in result.warnings]

    # No value held, nothing named
    result, _ = _provider({'model': 'm', 'apikey': 'k', 'region': ''}, **rules)
    assert not any('used region' in w['message'] for w in result.warnings)


def test_a_secret_rule_gives_its_fixed_notice_once_to_a_config_holding_the_key_and_never_names_it():
    # The only key every pipe saved before a conversion holds may be the secret the node
    # dropped: a secret rule hangs a notice on it that names nothing of the value
    notice = 'this node no longer holds a key: if it was the variable EXAMPLE_APIKEY, give it to a connection'
    rules = {'dropped': ['apikey', 'serverbase'], 'warn': [{'key': 'apikey', 'message': notice, 'secret': True}]}

    # A current config holding the key, its own or a variable: the notice, once, without the value
    for stored in ('sk-OWN-key', '${EXAMPLE_APIKEY}'):
        result, kept = _provider({'model': 'm', 'apikey': stored}, **rules)
        messages = [w['message'] for w in result.warnings]
        assert not result.errors and kept == {'model': 'm'}
        assert messages.count(notice) == 1 and not any(stored in m for m in messages)

    # An old config holding it in a block
    result, _ = _provider({'profile': 'api', 'api': {'model': 'm', 'apikey': 'sk-OWN-key'}}, **rules)
    assert [w['message'] for w in result.warnings].count(notice) == 1

    # A config without the key, or with an empty one, is told nothing
    for config in ({'model': 'm'}, {'model': 'm', 'apikey': ''}):
        result, _ = _provider(config, **rules)
        assert notice not in [w['message'] for w in result.warnings]

    # A secret rule whose author wrote {value} into it is malformed (the CI rule check refuses it)
    # and gives nothing: no notice of a secret rule can ever hold the value
    result, _ = _provider(
        {'model': 'm', 'apikey': 'sk-OWN-key'},
        dropped=['apikey', 'serverbase'],
        warn=[{'key': 'apikey', 'message': 'the key was {value}', 'secret': True}],
    )
    assert not any('sk-OWN-key' in w['message'] or 'the key was' in w['message'] for w in result.warnings)

    # A rule whose secret is anything but true is an ordinary rule: with no {value}, it is skipped
    result, _ = _provider(
        {'model': 'm', 'apikey': 'k'},
        dropped=['apikey', 'serverbase'],
        warn=[{'key': 'apikey', 'message': notice, 'secret': 'yes'}],
    )
    assert notice not in [w['message'] for w in result.warnings]


def test_a_named_url_never_carries_its_credentials():
    # The warning is shown to the person and may be logged: a URL loses its userinfo, query and fragment
    rules = {
        'dropped': ['apikey', 'serverbase', 'base_url'],
        'warn': [{'key': 'base_url', 'message': 'this pipe used the server {value}'}],
    }
    for stored, named in (
        ('https://user:secret@host.example/v1?key=sk-123#part', 'https://host.example/v1'),
        ('http://token@gpu.lan:8000/v1', 'http://gpu.lan:8000/v1'),
        ('https://host.example/v1', 'https://host.example/v1'),
        ('${ROCKETRIDE_SERVER_URL}', '${ROCKETRIDE_SERVER_URL}'),
        # URL-like but unparsable (an unmatched bracket; userinfo or a query with no scheme
        # and host): what in it is a secret cannot be told, so a fixed marker is named
        ('https://user:secret@[::1/v1?key=sk-123#part', '(a URL that could not be parsed; open the pipe to see it)'),
        ('user:secret@host.example/v1', '(a URL that could not be parsed; open the pipe to see it)'),
        ('host.example/v1?key=sk-123', '(a URL that could not be parsed; open the pipe to see it)'),
        # Several URLs in one value: a later one's userinfo never comes out with the first's host.
        # A list is named URL by URL only when no item holds userinfo: a password holding
        # ",<scheme>://" splits the same way (https://user:123,x://q@host, user:123 read as a
        # host and port), so a list whose items hold userinfo is cut to its last '@' and named
        # by its last host, never one item at a time
        ('http://a.lan:8529, https://b.lan:8529/db?key=sk-123', 'http://a.lan:8529,https://b.lan:8529/db'),
        ('http://a.lan:8529 http://b.lan:8529', 'http://a.lan:8529,http://b.lan:8529'),
        ('http://user:secret@a.lan:8529, https://token@b.lan:8529/db?key=sk-123', 'http://b.lan:8529/db'),
        ('http://a.lan:8529,http://user:secret@b.lan:8529', 'http://b.lan:8529'),
        ('http://a.lan:8529 http://user:secret@b.lan:8529', 'http://b.lan:8529'),
        # The review's input: a password holding ",x://" never prints the user or the password's start
        ('https://user:p,x://secret@host.example/db', 'https://host.example/db'),
        ('https://user:123,x://secret@host.example/db', 'https://host.example/db'),
        # Review 2: the '@' in what reads as the second item's path; any '@' after '://' is never a list
        ('https://user:123,x://h2/secret@host.example/db', 'https://host.example/db'),
        # A comma inside one URL's query never makes its tail stand alone
        ('https://host.example/v1?key=sk-123,sk-456', 'https://host.example/v1'),
        # A '/', '#' or '?' inside the password ended urlsplit's host early, so its '@' stripped nothing:
        # everything between :// and the last '@' goes before the URL is read
        ('https://user:pa/secret@host.example/x', 'https://host.example/x'),
        ('https://user:pa#secret@host.example', 'https://host.example'),
        ('https://user:p?secret@host.example/v1?key=sk-123', 'https://host.example/v1'),
        # CodeRabbit on #3745: a comma inside a query or fragment is no list boundary, so the
        # text after it never stands alone as a URL of its own
        ('https://host.example/v1?key=sk-123,https://sk-456', 'https://host.example/v1'),
        ('https://host.example/v1#sk-123,https://sk-456', 'https://host.example/v1'),
        # CodeRabbit on #3745: an '@' that may sit in a query or fragment never makes what follows
        # it the host; when it cannot be told from a password's '?' or '#', the marker is named
        (
            'https://host.example/v1?token=prefix@private-token',
            '(a URL that could not be parsed; open the pipe to see it)',
        ),
        ('https://host.example/v1#part@private-token', '(a URL that could not be parsed; open the pipe to see it)'),
        (
            'https://user:pw@host.example/v1?t=a@private-token',
            '(a URL that could not be parsed; open the pipe to see it)',
        ),
        ('https://user:1234?secret@host.example', '(a URL that could not be parsed; open the pipe to see it)'),
        # CodeRabbit on #3745, round 2: a port from the environment is no password; the '@' after the
        # query can then not be told from a password's, so the marker is named, never the query's text
        (
            'https://host.example:${ROCKETRIDE_PORT}/v1?token=a@private-token',
            '(a URL that could not be parsed; open the pipe to see it)',
        ),
        # CodeRabbit T20 on #3745: a whole authority, then an '@' after its '/', is the path's or a password's
        # holding a '/': which cannot be told, so the path's text is never named as the server
        ('https://host.example/team@site/items', '(a URL that could not be parsed; open the pipe to see it)'),
        ('https://u@host.example/team@site/items', '(a URL that could not be parsed; open the pipe to see it)'),
    ):
        result, _ = _provider({'model': 'm', 'base_url': stored}, **rules)
        messages = [w['message'] for w in result.warnings]
        assert f'this pipe used the server {named}' in messages, stored
        assert not any(
            secret in message
            for message in messages
            for secret in ('secret', 'sk-123', 'sk-456', 'token@', 'part', 'private')
        ), stored


def test_a_block_an_earlier_selection_left_behind_never_refuses_or_is_named():
    # A switch of the selector writes one key and leaves the other branch's block in the
    # file, never read: its values say nothing about where the pipe runs
    rules = {'warn': [{'key': 'region', 'message': 'this pipe used region {value}'}]}
    left_behind = {'serverbase': 'http://localhost:8000/v1', 'region': 'cn'}
    result, _ = _provider({'profile': 'api', 'api': {'model': 'm'}, 'local': left_behind}, **rules)
    assert REFUSED not in [e['message'] for e in result.errors]
    assert not any('used region' in w['message'] for w in result.warnings)

    # The block the selector names is read: its server is refused
    result, _ = _provider({'profile': 'api', 'api': {'model': 'm', 'serverbase': 'http://localhost:8000/v1'}})
    assert [e['message'] for e in result.errors] == [REFUSED]


def test_an_unresolvable_selector_makes_every_block_count():
    # Which block takes effect is unknown when the selector names no profile (an unknown
    # name, a case mismatch, a ${...}): fail closed, so a server in any block is read
    left = {'serverbase': 'http://localhost:8000/v1'}
    for profile in ('nope', 'API', '${ROCKETRIDE_PROFILE}'):
        result, _ = _provider({'profile': profile, 'api': {'model': 'm'}, 'other': left})
        assert [e['message'] for e in result.errors] == [REFUSED], profile


def test_an_old_config_with_no_selector_reads_its_default_profiles_block():
    # The legacy default profile takes effect when the old config stores no selector
    result, _ = _provider({'api': {'model': 'm', 'serverbase': 'http://localhost:8000/v1'}})
    assert [e['message'] for e in result.errors] == [REFUSED]


def test_a_key_inside_a_schema_group_is_refused_and_named():
    # A C++ node reads its settings from a "parameters" group: it is no selection, so it
    # always takes effect, and a refuse or warn rule reads the keys inside it
    group_schema = {
        'capabilities': 0,
        'params': [],
        'properties': [
            {'name': 'parameters', 'properties': [{'name': 'account', 'path': 'parameters.account', 'type': 'string'}]}
        ],
    }
    legacy = {
        'dropped': ['serverbase', 'region'],
        'refuse': [{'key': 'serverbase', 'in': ['http://localhost:8000/v1'], 'message': REFUSED}],
        'warn': [{'key': 'region', 'message': 'this pipe used region {value}'}],
    }

    def lookup_group(provider):
        return (group_schema, {'title': 'Group', 'legacy': legacy}) if provider == 'grouped' else (None, None)

    refused = convert_pipeline(
        pipe({'parameters': {'account': 'a', 'serverbase': 'http://localhost:8000/v1'}}, provider='grouped'),
        lookup_group,
    )
    assert [e['message'] for e in refused.errors] == [REFUSED]

    named = convert_pipeline(pipe({'parameters': {'account': 'a', 'region': 'cn'}}, provider='grouped'), lookup_group)
    assert not named.errors
    assert config_of(named) == {'parameters': {'account': 'a'}}
    assert 'this pipe used region cn' in [w['message'] for w in named.warnings]


def test_a_key_inside_a_schema_group_with_no_members_is_refused_and_named():
    # A group that declares no members has an undotted path and no member leaves: it is found
    # from the schema's group declaration, so a plain refuse key inside it never fails open
    open_schema = {'capabilities': 0, 'params': [], 'properties': [{'name': 'parameters', 'properties': []}]}
    legacy = {
        'dropped': ['serverbase', 'region'],
        'refuse': [{'key': 'serverbase', 'in': ['http://localhost:8000/v1'], 'message': REFUSED}],
        'warn': [{'key': 'region', 'message': 'this pipe used region {value}'}],
    }

    def lookup_open(provider):
        return (open_schema, {'title': 'Open', 'legacy': legacy}) if provider == 'open' else (None, None)

    config = {'parameters': {'serverbase': 'http://localhost:8000/v1'}}
    refused = convert_pipeline(pipe(config, provider='open'), lookup_open)
    assert [e['message'] for e in refused.errors] == [REFUSED]
    assert config_of(refused) == config and not refused.touched

    named = convert_pipeline(pipe({'parameters': {'region': 'cn'}}, provider='open'), lookup_open)
    assert 'this pipe used region cn' in [w['message'] for w in named.warnings]


def test_an_object_or_a_list_value_is_named_by_a_marker_never_by_its_contents():
    # _named_value redacts URL-like text only: an object or a list could hold anything, so a
    # warning names a fixed marker for it, at the root or at a dotted path
    rules = {
        'dropped': ['apikey', 'serverbase', 'region', 'parameters'],
        'warn': [
            {'key': 'region', 'message': 'this pipe used region {value}'},
            {'key': 'parameters.endpoint', 'message': 'this pipe used the endpoint {value}'},
        ],
    }
    for stored, marker in (({'token': 'sk-secret'}, '<object>'), (['sk-secret', 'cn'], '<list>')):
        result, _ = _provider({'model': 'm', 'region': stored, 'parameters': {'endpoint': stored}}, **rules)
        messages = [w['message'] for w in result.warnings]
        assert f'this pipe used region {marker}' in messages, stored
        assert f'this pipe used the endpoint {marker}' in messages, stored
        assert not any('sk-secret' in message for message in messages), messages


def test_a_dotted_key_is_read_at_exactly_that_path():
    # A C++ node whose parameters all moved to its connection has no group left to read the old
    # values through: a rule names the path the old value sat at, whatever the schema declares
    rules = {
        'dropped': ['apikey', 'parameters'],
        'refuse': [{'key': 'parameters.serverbase', 'notIn': ['https://api.example.com/v1'], 'message': REFUSED}],
        'warn': [{'key': 'parameters.region', 'message': 'this pipe used region {value}'}],
    }

    # A dotted warn fires with its value, redacted as a plain key's is
    result, kept = _provider({'model': 'm', 'parameters': {'region': ' cn '}}, **rules)
    assert not result.errors and kept == {'model': 'm'}
    assert 'this pipe used region cn' in [w['message'] for w in result.warnings]
    result, _ = _provider(
        {'model': 'm', 'parameters': {'region': 'https://u:secret@host.example/r?k=x'}},
        **{**rules, 'warn': [{'key': 'parameters.region', 'message': 'used {value}'}]},
    )
    assert 'used https://host.example/r' in [w['message'] for w in result.warnings]

    # A dotted refuse refuses, and leaves the pipe as saved
    config = {'model': 'm', 'parameters': {'serverbase': 'http://localhost:8000/v1'}}
    result, kept = _provider(config, **rules)
    assert [e['message'] for e in result.errors] == [REFUSED] and kept == config

    # A missing path, an empty value, or a path through a non-object is silent
    for config in (
        {'model': 'm'},
        {'model': 'm', 'parameters': {}},
        {'model': 'm', 'parameters': {'serverbase': '', 'region': ''}},
        {'model': 'm', 'parameters': 'not an object'},
        {'model': 'm', 'region': 'cn', 'serverbase': 'http://localhost:8000/v1'},
    ):
        result, _ = _provider(config, **rules)
        assert not result.errors, config
        assert not any('used region' in w['message'] for w in result.warnings), config


def test_a_plain_key_is_not_read_as_a_path():
    # A plain key keeps reading the root and the active blocks only: a stored parameters
    # block the schema declares no group for is not one of them
    rules = {
        'dropped': ['apikey', 'parameters', 'region'],
        'warn': [{'key': 'region', 'message': 'this pipe used region {value}'}],
    }
    result, _ = _provider({'model': 'm', 'region': 'cn'}, **rules)
    assert 'this pipe used region cn' in [w['message'] for w in result.warnings]
    result, _ = _provider({'model': 'm', 'parameters': {'region': 'cn'}}, **rules)
    assert not any('used region' in w['message'] for w in result.warnings)


def test_a_malformed_warn_rule_is_skipped():
    config = {'model': 'm', 'region': 'cn'}
    for warn in (7, ['x'], [{'key': 'region'}], [{'key': 'region', 'message': 'names nothing'}]):
        result, kept = _provider(config, dropped=['apikey', 'serverbase', 'region'], warn=warn)
        assert not result.errors and kept == {'model': 'm'}, warn
        assert not any('names nothing' in w['message'] for w in result.warnings), warn


def test_a_node_without_refuse_rules_converts_as_before():
    result = convert({'strategy': 'token', 'token': {'chunk_size': 400}, 'provider': 'x'})
    assert not result.errors and result.touched


#: The repository root (this file is packages/ai/tests/ai/modules/task/).
REPO = Path(__file__).resolve().parents[6]

#: The members a refuse rule may have.
REFUSE_RULE_MEMBERS = {'key', 'message', 'in', 'notIn', 'hostNotUnder', 'absent'}


def _strip_jsonc():
    """The node lint's own JSONC reader (services files carry // comments and trailing commas)."""
    spec = importlib.util.spec_from_file_location('_lint_node_code_for_refuse', REPO / 'scripts' / 'lint-node-code.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.strip_jsonc


#: The members a warn rule may have.
WARN_RULE_MEMBERS = {'key', 'message', 'secret'}


def _state_key_rule_problems(where: str, legacy: dict, service: dict) -> list:
    """
    Every malformed ``legacy.stateKey`` rule of one services file (O14/A9).

    The converter skips a malformed rule, which would bring back the full
    rescan it exists to prevent, so CI names it: the known members only; a
    ``key`` template; a ``store`` template; a ``storeWhenEmpty`` list of
    ``.suffix`` patterns; ``requires`` a list of paths; and every ``{=field}``
    a PLAIN field of the node's credential type, the only connection value
    the server ever folds into a key the engine sees.

    Args:
        where: The file, as the problems name it.
        legacy: Its ``legacy`` block.
        service: The whole definition (its ``credentials`` block names the type).

    Returns:
        One line per problem.
    """
    if 'stateKey' not in legacy:
        return []
    rule = legacy['stateKey']
    at = f'{where} legacy.stateKey'
    if not isinstance(rule, dict):
        return [f'{at}: not an object']
    problems = []
    # The pin carries a caller-typed accessKeyId into the endpoint subkey, which is
    # harmless only because no pinned node opens the shared key store
    # (kvsfile://data/keystore.json): the engine opens it for "sync" endpoints
    # alone (endpoint.cpp, PROTOCOL_CAPS::SYNC). A pinned node that gains "sync"
    # would let one caller read or reset another's delta state: that needs its
    # own design first (prove the caller, then a namespaced key), never this rule
    if 'sync' in (service.get('capabilities') or []):
        problems.append(
            f'{at}: the node declares "sync", so its pinned key would name an entry of the key store '
            'every caller shares; a pin on a sync node needs its own design first (see '
            '_state_key_rule_problems in test_task_convert.py)'
        )
    if set(rule) - task_convert.STATE_KEY_RULE_MEMBERS:
        problems.append(f'{at}: unknown members {sorted(set(rule) - task_convert.STATE_KEY_RULE_MEMBERS)}')
    for member in ('key', 'store'):
        if not isinstance(rule.get(member), str) or not rule[member]:
            problems.append(f'{at}: no {member} template')
    fallback = rule.get('storeWhenEmpty', [])
    if not isinstance(fallback, list) or not all(
        isinstance(entry, str) and entry.startswith('.') for entry in fallback
    ):
        problems.append(f'{at}: storeWhenEmpty is not a list of .suffix patterns')
    required = rule.get('requires', [])
    if not isinstance(required, list) or not all(isinstance(path, str) and path for path in required):
        problems.append(f'{at}: requires is not a list of paths')
    fields = task_convert._STATE_PLACEHOLDER.findall(rule.get('key') or '')
    ctype = (service.get('credentials') or {}).get('type')
    for connection, name, _default in fields:
        if not connection:
            continue
        from ai.modules.task.task_credentials import _plain_field

        if not isinstance(ctype, str) or not _plain_field(ctype, name):
            problems.append(f'{at}: {{={name}}} is no plain field of the {ctype!r} credential type')
    return problems


def _warn_rule_problems(where: str, legacy: dict) -> list:
    """
    Every malformed ``legacy.warn`` rule of one services file: a key and a message naming ``{value}``, nothing else.

    Args:
        where: The file, as the problems name it.
        legacy: Its ``legacy`` block.

    Returns:
        The problems, one line each.
    """
    if 'warn' not in legacy:
        return []
    rules = legacy['warn']
    if not isinstance(rules, list) or not rules:
        return [f'{where}: legacy.warn is not a non-empty list']
    problems = []
    for index, rule in enumerate(rules):
        at = f'{where} legacy.warn[{index}]'
        if not isinstance(rule, dict):
            problems.append(f'{at}: not an object')
            continue
        if set(rule) - WARN_RULE_MEMBERS:
            problems.append(f'{at}: unknown members {sorted(set(rule) - WARN_RULE_MEMBERS)}')
        if not isinstance(rule.get('key'), str) or not rule['key'].strip():
            problems.append(f'{at}: no string key')
        if 'secret' in rule and rule['secret'] is not True:
            problems.append(f'{at}: secret is not true')
        if rule.get('secret') is True:
            # A secret's notice names nothing of it
            if not isinstance(rule.get('message'), str) or not rule['message'].strip():
                problems.append(f'{at}: no message')
            elif '{value}' in rule['message']:
                problems.append(f'{at}: a secret rule names {{value}}')
        elif not isinstance(rule.get('message'), str) or '{value}' not in rule['message']:
            problems.append(f'{at}: no message naming {{value}}')
    return problems


def _engine_schema(provider: str):
    """The resolved schema the converter reads ``provider`` by, or None when the engine does not know it."""
    return task_convert.default_schema_lookup(provider)[0]


def _dotted_key_problems(where: str, legacy: dict, service: dict, schema_of) -> list:
    """
    Every dotted ``legacy.refuse`` or ``legacy.warn`` key that names no path the old value could have sat at.

    A dotted key is read at exactly that path of the stored config. It must be
    a path the node's schema stores (a leaf of the root, a group or a branch,
    a selector, or a declared group itself, ``parameters.auth``), or a path
    the converter drops through ``legacy.dropped``,
    read as it reads a plain dropped key (``_Component._is_dropped`` over
    ``_without_dropped``'s two levels): the root block named bare
    (``parameters``), or the key inside it named bare or qualified by the block
    (``url``, ``parameters.url``). That inner route takes exactly two segments
    and a block that is real (a group of the schema, a legacy profile or a
    selector's branch): ``url`` dropped on its own would otherwise pass a
    misspelt ``parametrs.url``, a block nobody writes, whose rule never fires.
    The old editor's implicit ``parameters`` stub does not count: a rule's
    path is dropped explicitly or not at all. Anything else is a typo, and
    the rule would never fire.

    Args:
        where: The file, as the problems name it.
        legacy: Its ``legacy`` block.
        service: The whole services file (its ``protocol`` names the node).
        schema_of: ``provider -> resolved schema or None``.

    Returns:
        The problems, one line each.
    """
    dotted = [
        (f'legacy.{kind}[{index}]', rule['key'])
        for kind in ('refuse', 'warn')
        for index, rule in enumerate(legacy.get(kind) if isinstance(legacy.get(kind), list) else [])
        if isinstance(rule, dict) and isinstance(rule.get('key'), str) and '.' in rule['key']
    ]
    if not dotted:
        return []
    schema = _schema_for_service(service, schema_of)
    if schema is None:
        return [f'{where}: no schema for {service.get("protocol")!r} to check its dotted keys against']
    worker = task_convert._Component('check', 'check', schema, legacy)
    plan = worker.plan
    paths = {leaf.path for leaf in plan.root_leaves.values()} | {selector.path for selector in plan.selectors}
    paths |= {leaf.path for s in plan.selectors for leaves in s.branches.values() for leaf in leaves.values()}
    paths |= _group_paths(schema.get('properties'))
    blocks = plan.groups | set(worker.profiles) | {branch for s in plan.selectors for branch in s.branches}
    # A two-segment key legacy.dropped names in exactly that form is no typo, its block gone from the
    # schema or not (R322): the bare-name route keeps its real-block guard against a misspelt block
    explicit = {name for name in legacy.get('dropped') or [] if isinstance(name, str)}
    problems = []
    for at, key in dotted:
        parts = key.split('.')
        if key in paths or worker._is_dropped(parts[0], None):
            continue
        if len(parts) == 2 and parts[0] in blocks and worker._is_dropped(parts[1], parts[0]):
            continue
        if len(parts) == 2 and key in explicit:
            continue
        problems.append(f'{where} {at}: dotted key {key!r} is neither a schema path nor dropped by legacy.dropped')
    return problems


def _group_paths(props) -> set:
    """
    The path of every group a resolved schema declares, at the root, nested, or inside a branch.

    A group (``parameters``, ``parameters.auth``) is a path the stored config
    holds an object at, so a dotted key may name it as it names a leaf.

    Args:
        props: A ``properties`` list of the resolved schema.

    Returns:
        The group paths.
    """
    found = set()
    for prop in props if isinstance(props, list) else []:
        if not isinstance(prop, dict):
            continue
        if isinstance(prop.get('enum'), dict):
            for body in prop['enum'].values():
                found |= _group_paths(body.get('properties') if isinstance(body, dict) else None)
            continue
        members = prop.get('properties')
        if isinstance(members, list) and prop.get('type') != 'array':
            path = prop.get('path') or prop.get('name')
            if isinstance(path, str) and path:
                found.add(path)
            found |= _group_paths(members)
    return found


def _schema_for_service(service: dict, schema_of):
    """The resolved schema of the node a services file declares (its ``protocol`` less ``://``), or None."""
    protocol = service.get('protocol')
    if not isinstance(protocol, str) or not protocol.endswith('://'):
        return None
    return schema_of(protocol[: -len('://')])


def _scope_rule_problems(where: str, legacy: dict, service: dict, schema_of) -> list:
    """
    A malformed ``legacy.scopeFromPaths`` rule, read against the node's schema as the converter reads it.

    Args:
        where: The file, as the problems name it.
        legacy: Its ``legacy`` block.
        service: The whole services file (its ``protocol`` names the node).
        schema_of: ``provider -> resolved schema or None``.

    Returns:
        The problems, one line each.
    """
    if 'scopeFromPaths' not in legacy:
        return []
    schema = _schema_for_service(service, schema_of)
    if schema is None:
        return [f'{where}: no schema for {service.get("protocol")!r} to check legacy.scopeFromPaths against']
    plan = task_convert._index_schema(schema)
    return [
        f'{where} legacy.scopeFromPaths: {problem}'
        for problem in task_convert.scope_rule_problems(legacy['scopeFromPaths'], plan, legacy.get('dropped') or [])
    ]


def _door_scope_rule_problems(where: str, legacy: dict, service: dict, schema_of) -> list:
    """
    A malformed ``legacy.doorScope`` rule, read against the node's schema as the converter reads it.

    Args:
        where: The file, as the problems name it.
        legacy: Its ``legacy`` block.
        service: The whole services file (its ``protocol`` names the node).
        schema_of: ``provider -> resolved schema or None``.

    Returns:
        The problems, one line each.
    """
    if 'doorScope' not in legacy:
        return []
    schema = _schema_for_service(service, schema_of)
    if schema is None:
        return [f'{where}: no schema for {service.get("protocol")!r} to check legacy.doorScope against']
    plan = task_convert._index_schema(schema)
    return [
        f'{where} legacy.doorScope: {problem}'
        for problem in task_convert.door_scope_rule_problems(legacy['doorScope'], plan)
    ]


def _clamped_rule_problems(where: str, legacy: dict, service: dict, schema_of) -> list:
    """
    A malformed ``legacy.clamped`` rule, read against the node's schema as the converter reads it.

    Args:
        where: The file, as the problems name it.
        legacy: Its ``legacy`` block.
        service: The whole services file (its ``protocol`` names the node).
        schema_of: ``provider -> resolved schema or None``.

    Returns:
        The problems, one line each.
    """
    if 'clamped' not in legacy:
        return []
    schema = _schema_for_service(service, schema_of)
    if schema is None:
        return [f'{where}: no schema for {service.get("protocol")!r} to check legacy.clamped against']
    plan = task_convert._index_schema(schema)
    return [
        f'{where} legacy.clamped: {problem}' for problem in task_convert.clamped_rule_problems(legacy['clamped'], plan)
    ]


def _dropped_entry_problems(where: str, legacy: dict, service: dict, schema_of) -> list:
    """
    A malformed conditional ``legacy.dropped`` entry, read against the node's schema as the converter reads it (D15).

    An entry is a key, dropped always, or ``{"key": ..., "when": {...}}``,
    dropped only where its ``when`` holds. The ``when`` has a credentials
    block's grammar (``task_credentials.read_when``: root settings of the
    schema that are no parameter, a non-empty list of distinct texts or
    null, each text one its enum lists), and the key is still a setting
    of the schema: where the ``when`` is false the key is kept, and a key
    the schema does not take would fail the config. The converter skips a
    malformed entry, so its key would never be dropped.

    Args:
        where: The file, as the problems name it.
        legacy: Its ``legacy`` block.
        service: The whole services file (its ``protocol`` names the node).
        schema_of: ``provider -> resolved schema or None``.

    Returns:
        The problems, one line each.
    """
    from ai.modules.task.task_credentials import read_when

    entries = legacy.get('dropped')
    conditional = [
        (index, entry)
        for index, entry in enumerate(entries if isinstance(entries, list) else [])
        if isinstance(entry, dict)
    ]
    problems = [
        f'{where} legacy.dropped[{index}]: neither a key nor {{key, when}}'
        for index, entry in enumerate(entries if isinstance(entries, list) else [])
        if not isinstance(entry, (str, dict))
    ]
    if not conditional:
        return problems
    schema = _schema_for_service(service, schema_of)
    if schema is None:
        return [*problems, f'{where}: no schema for {service.get("protocol")!r} to check legacy.dropped against']
    plan = task_convert._index_schema(schema)
    leaves = plan.all_leaf_names()
    paths = {leaf.path for leaf in plan.root_leaves.values()} | {
        leaf.path for selector in plan.selectors for branch in selector.branches.values() for leaf in branch.values()
    }
    for index, entry in conditional:
        at = f'{where} legacy.dropped[{index}]'
        key = entry.get('key')
        if set(entry) != task_convert.DROPPED_ENTRY_MEMBERS:
            problems.append(f'{at}: members {sorted(entry)}, not key and when')
        if not isinstance(key, str) or not key:
            problems.append(f'{at}: no string key')
        elif key.split('.')[-1] not in leaves:
            problems.append(f'{at}: key {key!r} is no setting of the schema, so it cannot be kept where when is false')
        elif '.' in key and (key.count('.') != 1 or key not in paths):
            # The converter matches a qualified key by its whole path, one block deep (a root
            # selector's branch, a legacy profile or a root group): a qualifier that names no
            # block holding the setting would never drop it
            problems.append(
                f'{at}: key {key!r} is not the path of a setting one block deep (<block>.<setting>, '
                'as the schema stores it), so the converter would never drop it'
            )
        if entry.get('when') is None:
            problems.append(f'{at}: no when')
            continue
        try:
            read_when(entry['when'], schema, 'when')
        except ValueError as error:
            problems.append(f'{at}: {error}')
    return problems


def _refuse_rule_problems(root: Path, schema_of=_engine_schema) -> list:
    """
    Every malformed ``legacy.refuse``, ``legacy.warn`` or ``legacy.scopeFromPaths`` rule, or conditional
    ``legacy.dropped`` entry, under ``root``'s nodes.

    Args:
        root: A repository root (``nodes/src/nodes/*/services*.json`` under it).
        schema_of: ``provider -> resolved schema or None``; the engine's by
            default. Read only for a node with a scope rule or a dotted key.

    Returns:
        The problems, one line each by file and index; empty when every rule is well formed.
    """
    strip_jsonc = _strip_jsonc()
    problems = []
    for path in sorted((root / 'nodes' / 'src' / 'nodes').glob('*/services*.json')):
        service = json.loads(strip_jsonc(path.read_text(encoding='utf-8')))
        legacy = service.get('legacy') if isinstance(service, dict) else None
        if not isinstance(legacy, dict):
            continue
        where = path.relative_to(root).as_posix()
        problems.extend(_warn_rule_problems(where, legacy))
        problems.extend(_state_key_rule_problems(where, legacy, service))
        problems.extend(_scope_rule_problems(where, legacy, service, schema_of))
        problems.extend(_dotted_key_problems(where, legacy, service, schema_of))
        problems.extend(_door_scope_rule_problems(where, legacy, service, schema_of))
        problems.extend(_clamped_rule_problems(where, legacy, service, schema_of))
        problems.extend(_dropped_entry_problems(where, legacy, service, schema_of))
        if 'refuse' not in legacy:
            continue
        rules = legacy['refuse']
        if not isinstance(rules, list) or not rules:
            problems.append(f'{where}: legacy.refuse is not a non-empty list')
            continue
        for index, rule in enumerate(rules):
            at = f'{where} legacy.refuse[{index}]'
            if not isinstance(rule, dict):
                problems.append(f'{at}: not an object')
                continue
            if set(rule) - REFUSE_RULE_MEMBERS:
                problems.append(f'{at}: unknown members {sorted(set(rule) - REFUSE_RULE_MEMBERS)}')
            if not isinstance(rule.get('key'), str) or not rule['key'].strip():
                problems.append(f'{at}: no string key')
            if not isinstance(rule.get('message'), str) or not rule['message'].strip():
                problems.append(f'{at}: no message')
            modes = [mode for mode in ('in', 'notIn', 'hostNotUnder') if mode in rule]
            if len(modes) != 1:
                problems.append(f'{at}: needs exactly one of in / notIn / hostNotUnder, has {modes}')
                continue
            values = rule[modes[0]]
            if not isinstance(values, list) or not values or not all(isinstance(v, str) and v.strip() for v in values):
                problems.append(f'{at}: {modes[0]} is not a non-empty list of strings')
                continue
            # An absent value stands for the old default; one the rule would let through never acts
            if 'absent' in rule:
                absent = rule['absent']
                if not isinstance(absent, str) or not absent.strip():
                    problems.append(f'{at}: absent is not a non-empty string')
                    continue
                listed = {value.strip().lower().rstrip('/') for value in values}
                said = absent.strip().lower().rstrip('/')
                if (modes[0] == 'in' and said not in listed) or (modes[0] == 'notIn' and said in listed):
                    problems.append(f'{at}: absent is a value the rule does not refuse')
    return problems


def test_the_converter_loads_with_the_standard_library_and_its_own_package_alone():
    # Its contract (the module docstring): loadable by file with no engine. Every module-level import is the
    # standard library's or relative; what needs more (account.roots) is imported where it is used
    import ast
    import sys

    source = (REPO / 'packages' / 'ai' / 'src' / 'ai' / 'modules' / 'task' / 'task_convert.py').read_text('utf-8')
    outside = []
    for node in ast.parse(source).body:
        if isinstance(node, ast.Import):
            outside += [alias.name for alias in node.names if alias.name.split('.')[0] not in sys.stdlib_module_names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module != '__future__':
            if node.module.split('.')[0] not in sys.stdlib_module_names:
                outside.append(node.module)
    assert outside == []


def test_every_shipped_refuse_rule_is_well_formed():
    """
    The converter skips a malformed rule at run time, so a typo would fail OPEN: a pipe on a
    self-hosted server would convert onto the provider. CI catches it here instead: every rule a
    shipped services file carries has a string key, a non-empty message, and exactly one of
    `in` / `notIn` / `hostNotUnder` as a non-empty list of strings; a dotted key names a schema path or one
    legacy.dropped drops; a scopeFromPaths rule names two root arrays of the node's schema; a clamped
    rule names root numeric settings that have a bound.
    """
    problems = _refuse_rule_problems(REPO)
    assert not problems, '\n'.join(problems)


def test_a_trailing_dot_names_the_same_store():
    """A fully qualified host keeps its store: s3.us-east-1.amazonaws.com. is s3.us-east-1.amazonaws.com."""
    assert task_convert.store_pattern('https://s3.us-east-1.amazonaws.com./') == 's3.us-east-1.amazonaws.com'
    assert task_convert.store_pattern('minio.example.com.:9000') == 'minio.example.com:9000'
    assert task_convert.store_pattern('.') == ''


def test_a_sync_node_has_no_state_key_rule_at_run_time(monkeypatch):
    """A deployed node outside the shipped files that declares sync gets no rule, so its pin fills nothing."""
    rule = {'key': '{parameters.url}/{=accessKeyId}', 'store': '{parameters.url}'}
    raw = {'capabilities': ['internal', 'network', 'sync'], 'legacy': {'stateKey': rule}}
    monkeypatch.setattr(task_convert, 'default_schema_lookup', lambda provider: ({}, raw))
    assert task_convert.state_key_rule('custom_store') is None
    raw['capabilities'] = ['internal', 'network']
    assert task_convert.state_key_rule('custom_store') == rule


def test_a_pinned_node_that_declares_sync_is_refused():
    """A stateKey pin is safe only while no pinned node opens the shared key store ("sync"): CI says so."""
    rule = {'key': '{parameters.url}/{=accessKeyId}', 'store': '{parameters.url}'}
    service = {'capabilities': ['internal', 'network', 'sync'], 'credentials': {'type': 's3'}}
    problems = _state_key_rule_problems('objstore/services.aws.json', {'stateKey': rule}, service)
    assert any('declares "sync"' in problem for problem in problems), problems
    # Without sync, the same rule raises nothing of the kind
    service['capabilities'] = ['internal', 'network']
    problems = _state_key_rule_problems('objstore/services.aws.json', {'stateKey': rule}, service)
    assert not any('sync' in problem for problem in problems), problems


def test_the_well_formed_check_catches_each_kind_of_typo(tmp_path):
    """The check above, run on a services file with every kind of malformed rule, names each one."""
    nodes = tmp_path / 'nodes' / 'src' / 'nodes' / 'llm_example'
    nodes.mkdir(parents=True)
    (nodes / 'services.json').write_text(
        json.dumps(
            {
                'legacy': {
                    'refuse': [
                        'not an object',
                        {'key': 'serverbase', 'message': 'M'},
                        {'key': 'serverbase', 'message': 'M', 'in': ['a'], 'notIn': ['b']},
                        {'key': 'serverbase', 'message': '', 'notIn': ['b']},
                        {'message': 'M', 'in': ['a']},
                        {'key': 'serverbase', 'message': 'M', 'notIn': []},
                        {'key': 'serverbase', 'message': 'M', 'notin': ['b']},
                        {'key': 'authType', 'message': 'M', 'in': ['adc'], 'absent': ' '},
                        {'key': 'authType', 'message': 'M', 'in': ['adc'], 'absent': 'service_account'},
                    ],
                    'warn': [
                        'not an object',
                        {'key': 'region', 'message': 'names no value'},
                        {'message': 'used {value}'},
                        {'key': 'region', 'message': 'used {value}', 'in': ['cn']},
                        {'key': 'apikey', 'message': 'used {value}', 'secret': True},
                        {'key': 'apikey', 'message': 'M', 'secret': 'yes'},
                        {'key': 'apikey', 'message': ' ', 'secret': True},
                    ],
                }
            }
        ),
        encoding='utf-8',
    )
    report = '\n'.join(_refuse_rule_problems(tmp_path))
    for expected in (
        'legacy.refuse[0]: not an object',
        'legacy.refuse[1]: needs exactly one of in / notIn / hostNotUnder',
        'legacy.refuse[2]: needs exactly one of in / notIn / hostNotUnder',
        'legacy.refuse[3]: no message',
        'legacy.refuse[4]: no string key',
        'legacy.refuse[5]: notIn is not a non-empty list of strings',
        "legacy.refuse[6]: unknown members ['notin']",
        'legacy.refuse[7]: absent is not a non-empty string',
        'legacy.refuse[8]: absent is a value the rule does not refuse',
        'legacy.warn[0]: not an object',
        'legacy.warn[1]: no message naming {value}',
        'legacy.warn[2]: no string key',
        "legacy.warn[3]: unknown members ['in']",
        'legacy.warn[4]: a secret rule names {value}',
        'legacy.warn[5]: secret is not true',
        'legacy.warn[6]: no message',
    ):
        assert expected in report, expected


def _services(tmp_path, node, service):
    folder = tmp_path / 'nodes' / 'src' / 'nodes' / node
    folder.mkdir(parents=True)
    (folder / 'services.json').write_text(json.dumps(service), encoding='utf-8')


def test_the_well_formed_check_reads_scope_rules_and_dotted_keys_against_the_schema(tmp_path):
    """A scope rule or a dotted key that would never act (or act on the wrong field) fails the check."""
    _services(
        tmp_path,
        'store_bad',
        {
            'protocol': 'store_bad://',
            'legacy': {
                'dropped': ['accountKey', 'serverbase'],
                'refuse': [
                    {'key': 'parametrs.url', 'in': ['x'], 'message': 'M'},
                    # serverbase is dropped on its own, but parametrs is no block: nobody writes it
                    {'key': 'parametrs.serverbase', 'in': ['x'], 'message': 'M'},
                ],
                'warn': [
                    {'key': 'parameters.region', 'message': 'used {value}'},
                    # The inner route is one level deep, as _without_dropped reads it
                    {'key': 'parameters.serverbase.deep', 'message': 'used {value}'},
                ],
                'scopeFromPaths': {'field': 'account', 'from': 'includes', 'message': 'no value', 'extra': 1},
            },
        },
    )
    _services(
        tmp_path,
        'store_same',
        {
            'protocol': 'store_same://',
            'legacy': {'scopeFromPaths': {'field': 'label', 'from': 'label', 'message': DERIVED}},
        },
    )
    _services(tmp_path, 'store_unknown', {'legacy': {'scopeFromPaths': STORE_LEGACY['scopeFromPaths']}})
    _services(
        tmp_path,
        'store_good',
        {
            'protocol': 'store_good://',
            'legacy': {
                'dropped': ['accountKey', 'region', 'gone', 'old.url'],
                'profiles': {'old': {}},
                # A schema path; a key of a real block (a group, a profile) dropped by its short name or
                # qualified by its block; a block dropped whole
                'refuse': [{'key': 'parameters.account', 'in': ['x'], 'message': 'M'}],
                'warn': [
                    {'key': 'parameters.region', 'message': 'used {value}'},
                    {'key': 'parameters.accountKey', 'message': 'used {value}'},
                    {'key': 'old.url', 'message': 'used {value}'},
                    {'key': 'gone.deep.key', 'message': 'used {value}'},
                    # A declared group is a path too
                    {'key': 'parameters.auth', 'message': 'used {value}'},
                ],
                'scopeFromPaths': STORE_LEGACY['scopeFromPaths'],
            },
        },
    )
    _services(
        tmp_path,
        'store_grouped',
        {
            'protocol': 'store_grouped://',
            'legacy': {'scopeFromPaths': {'field': 'parameters.buckets', 'from': 'include', 'message': DERIVED}},
        },
    )
    _services(
        tmp_path,
        'store_ports',
        {
            'protocol': 'store_ports://',
            'legacy': {'scopeFromPaths': {'field': 'ports', 'from': 'include', 'message': DERIVED}},
        },
    )
    _services(tmp_path, 'store_null', {'protocol': 'store_null://', 'legacy': {'scopeFromPaths': None}})
    _services(
        tmp_path,
        'store_default',
        {'protocol': 'store_default://', 'legacy': {'scopeFromPaths': STORE_LEGACY['scopeFromPaths']}},
    )
    _services(
        tmp_path,
        'store_dropped',
        {
            'protocol': 'store_dropped://',
            'legacy': {'dropped': ['containers'], 'scopeFromPaths': STORE_LEGACY['scopeFromPaths']},
        },
    )
    with_default = copy.deepcopy(STORE_SCHEMA)
    next(p for p in with_default['properties'] if p['name'] == 'include')['default'] = ['dflt/x']
    schemas = {
        'store_default': with_default,
        'store_dropped': STORE_SCHEMA,
        'store_bad': STORE_SCHEMA,
        'store_same': STORE_SCHEMA,
        'store_good': STORE_SCHEMA,
        'store_grouped': STORE_SCHEMA,
        'store_ports': STORE_SCHEMA,
        'store_null': STORE_SCHEMA,
    }
    report = '\n'.join(_refuse_rule_problems(tmp_path, schemas.get))
    for expected in (
        "store_bad/services.json legacy.scopeFromPaths: unknown members ['extra']",
        'store_bad/services.json legacy.scopeFromPaths: no message naming {value}',
        "store_bad/services.json legacy.scopeFromPaths: field 'account' is no array the schema stores at the root",
        "store_bad/services.json legacy.scopeFromPaths: from 'includes' is no array the schema stores at the root",
        "store_bad/services.json legacy.refuse[0]: dotted key 'parametrs.url' is neither a schema path",
        "store_bad/services.json legacy.refuse[1]: dotted key 'parametrs.serverbase' is neither a schema path",
        "store_bad/services.json legacy.warn[0]: dotted key 'parameters.region' is neither a schema path",
        "store_bad/services.json legacy.warn[1]: dotted key 'parameters.serverbase.deep' is neither a schema path",
        "store_same/services.json legacy.scopeFromPaths: field 'label' is no array the schema stores at the root",
        'store_same/services.json legacy.scopeFromPaths: field and from name the same array',
        'store_unknown/services.json: no schema for None to check legacy.scopeFromPaths against',
        "store_grouped/services.json legacy.scopeFromPaths: field 'parameters.buckets' is no array the schema "
        'stores at the root',
        "store_ports/services.json legacy.scopeFromPaths: field 'ports' is an array whose items are no strings",
        'store_null/services.json legacy.scopeFromPaths: not an object',
        "store_default/services.json legacy.scopeFromPaths: from 'include' declares a default",
        "store_dropped/services.json legacy.scopeFromPaths: field 'containers' is dropped by legacy.dropped",
    ):
        assert expected in report, expected
    assert 'store_good' not in report, report


# =============================================================================
# legacy.scopeFromPaths (E5 D2): a store's scope field filled from its paths' first segments
# =============================================================================

#: The warning a derived scope gives, naming what was derived.
DERIVED = 'this pipe reads the containers {value}, from its include paths: the connection must allow them'

#: A store node after E5: an account label, the scope field, and paths that start with a container.
STORE_SCHEMA = {
    'capabilities': 0,
    'params': [],
    'properties': [
        {
            'name': 'parameters',
            'properties': [
                {'name': 'account', 'path': 'parameters.account', 'type': 'string'},
                # A grouped array (never a root array a scope rule may name) and a nested group
                {
                    'name': 'buckets',
                    'path': 'parameters.buckets',
                    'type': 'array',
                    'item': {'name': 'bucket', 'type': 'string'},
                },
                {
                    'name': 'auth',
                    'path': 'parameters.auth',
                    'properties': [{'name': 'user', 'path': 'parameters.auth.user', 'type': 'string'}],
                },
            ],
        },
        {'name': 'containers', 'path': 'containers', 'type': 'array', 'item': {'name': 'container', 'type': 'string'}},
        {'name': 'include', 'path': 'include', 'type': 'array', 'item': {'name': 'path', 'type': 'string'}},
        {'name': 'label', 'path': 'label', 'type': 'string'},
        # A root array of numbers: no scope field, since names are written to it
        {'name': 'ports', 'path': 'ports', 'type': 'array', 'item': {'name': 'port', 'type': 'integer'}},
    ],
}
STORE_LEGACY = {
    'dropped': ['accountKey'],
    'scopeFromPaths': {'field': 'containers', 'from': 'include', 'message': DERIVED},
}


def _store(config, **legacy):
    """Convert one store component and return (result, its config as it stands); ``legacy`` overrides members."""

    def lookup_store(provider):
        return (
            (STORE_SCHEMA, {'title': 'Store', 'legacy': {**STORE_LEGACY, **legacy}})
            if provider == 'store'
            else (None, None)
        )

    result = convert_pipeline(pipe(config, provider='store'), lookup_store)
    return result, result.pipeline['components'][0]['config']


def _derived(*names):
    return DERIVED.replace('{value}', ', '.join(names))


def test_a_scope_is_derived_from_the_first_segment_of_each_path_and_named():
    config = {'parameters': {'account': 'acct'}, 'include': ['beta/docs/*', 'alpha/x', '/beta/more', 'alpha']}
    result, kept = _store(config)

    assert not result.errors and result.touched
    assert kept == {**config, 'containers': ['alpha', 'beta']}
    assert [w['message'] for w in result.warnings] == [_derived('alpha', 'beta')]


def test_a_derived_scope_is_the_same_whatever_the_order_of_the_paths():
    first, _ = _store({'include': ['b/1', 'a/2', 'c', 'a/3']})
    second, _ = _store({'include': ['c', 'a/3', 'b/1', 'a/2']})
    assert config_of(first)['containers'] == config_of(second)['containers'] == ['a', 'b', 'c']


def test_an_older_pipes_path_objects_are_read_as_their_paths():
    # Older pipes store an include item as {path, flags...}; the engine reads both forms
    result, kept = _store({'include': [{'path': 'docs/2024/*', 'index': True}, 'reports/q1']})
    assert not result.errors
    assert kept['containers'] == ['docs', 'reports']


@pytest.mark.parametrize('scope', [None, ['alpha']])
@pytest.mark.parametrize('entry', [{'path': 7}, {'index': True}, {'path': None}, 7, None, ['alpha/y']])
def test_an_include_entry_that_is_no_path_refuses_and_the_pipe_is_left_as_saved(scope, entry):
    # Skipping it would leave whatever the node makes of it unchecked against the scope
    config = {'include': ['alpha/x', entry]}
    if scope is not None:
        config['containers'] = scope
    result, kept = _store(config)
    assert [e['message'] for e in result.errors] == [
        'include holds an entry that is not a path (a path string or an object with a path string), so it '
        'cannot be checked against containers: write every include entry as a path'
    ]
    assert kept == config and not result.touched


def test_paths_inside_a_listed_scope_are_left_alone():
    config = {'containers': ['alpha', 'beta'], 'include': ['alpha/x', 'beta/y/*']}
    result, kept = _store(config)
    assert not result.errors and not result.warnings and not result.touched
    assert kept == config


def test_a_path_outside_a_listed_scope_is_refused_and_the_pipe_left_as_saved():
    config = {'containers': ['alpha'], 'include': ['alpha/x', 'gamma/y']}
    result, kept = _store(config)
    assert [e['message'] for e in result.errors] == [
        'the include path gamma/y starts with gamma, which containers does not list: add it to containers or remove the path'
    ]
    assert kept == config and not result.touched


@pytest.mark.parametrize(
    'path',
    [
        '*/docs',
        'data-*/x',
        'c?/x',
        '[ab]/x',
        '${ROCKETRIDE_CONTAINER}/x',
        # A scheme or a drive, . or .., and whitespace at either edge (refused, never trimmed)
        's3://bucket/x',
        'C:\\data\\x',
        'alpha:1/x',
        './x',
        '../x',
        '.',
        ' alpha/x',
        'alpha /x',
        ' /alpha/x',
        'alpha ',
    ],
)
def test_a_first_segment_that_is_no_single_name_is_refused(path):
    # A wildcard or a placeholder is no container a connection could allow, listed or not
    for config in ({'include': ['alpha/x', path]}, {'containers': ['alpha'], 'include': [path]}):
        result, kept = _store(config)
        assert len(result.errors) == 1 and 'names no single one of its containers' in result.errors[0]['message']
        assert kept == config and not result.touched


@pytest.mark.parametrize('path', ['alpha/../beta', 'alpha/x/../../beta/y', 'alpha\\..\\beta'])
def test_a_path_that_climbs_out_of_its_first_segment_is_refused(path):
    # alpha/../beta reads beta, not alpha: deriving or checking alpha would be wrong either way
    for config in ({'include': [path]}, {'containers': ['alpha'], 'include': [path]}):
        result, kept = _store(config)
        assert len(result.errors) == 1 and 'has a .. segment' in result.errors[0]['message'], config
        assert kept == config and not result.touched


def test_a_set_scope_that_is_no_list_is_never_overwritten():
    # A string is one listed name: a path inside it is left alone, one outside it refused
    config = {'containers': 'alpha', 'include': ['alpha/x']}
    result, kept = _store(config)
    assert not result.errors and not result.touched and kept == config
    config = {'containers': 'alpha', 'include': ['beta/x']}
    result, kept = _store(config)
    assert [e['message'] for e in result.errors] == [
        'the include path beta/x starts with beta, which containers does not list: add it to containers or remove the path'
    ]
    assert kept == config and not result.touched

    # A placeholder or any other value cannot be checked: every path is refused, with one fixed message
    uncheckable = (
        'containers is set to a value that is not a list of names (a ${...} placeholder or another value that '
        'cannot be read here), so the include paths cannot be checked against it: write containers as a list of names'
    )
    for listed in ('${CONTAINERS}', 'x-${SUFFIX}', {'name': 'a'}, 7, True):
        config = {'containers': listed, 'include': ['a/x']}
        result, kept = _store(config)
        assert [e['message'] for e in result.errors] == [uncheckable], listed
        assert kept == config and not result.touched, listed

    # So does a list with any entry that is no readable name, even when the path is inside the others
    for listed in (['a', 7], ['a', ''], ['a', '  '], ['a', '${MORE}'], ['a', None], ['a', ['b']]):
        config = {'containers': listed, 'include': ['a/x']}
        result, kept = _store(config)
        assert [e['message'] for e in result.errors] == [uncheckable], listed
        assert kept == config and not result.touched, listed


@pytest.mark.parametrize('unset', [None, '', []])
def test_an_unset_scope_is_derived(unset):
    result, kept = _store({'containers': unset, 'include': ['beta/x', 'alpha']})
    assert not result.errors and kept['containers'] == ['alpha', 'beta']


def _store_with(schema, legacy):
    """A lookup for the store provider with its own schema and legacy block."""
    return lambda provider: (schema, {'title': 'Store', 'legacy': legacy}) if provider == 'store' else (None, None)


@pytest.mark.parametrize('member, default', [('containers', ['dflt']), ('include', ['dflt/x'])])
def test_a_scope_rule_whose_array_declares_a_default_refuses(member, default):
    # The check reads the stored values, the node the effective ones: an absent key takes the
    # default. An include default of dflt/x beside {containers: [alpha]} would pass the check
    # while the node reads dflt/x; a containers default of [dflt] beside {include: [beta/x]}
    # would be overwritten with a derived [beta]. So such a rule is malformed and refuses
    schema = copy.deepcopy(STORE_SCHEMA)
    next(p for p in schema['properties'] if p['name'] == member)['default'] = default
    old = {**STORE_LEGACY, 'selector': 'profile', 'default': 'default', 'profiles': {'default': {}}}
    for legacy in (STORE_LEGACY, old):
        for config in (
            {'containers': ['alpha']},
            {'include': ['beta/x']},
            {'containers': ['alpha'], 'include': ['alpha/x']},
            {'profile': 'default', 'containers': ['alpha'], 'include': ['beta/x']},
        ):
            if 'profile' in config and legacy is STORE_LEGACY:
                continue
            result = convert_pipeline(pipe(config, provider='store'), _store_with(schema, legacy))
            assert [e['message'] for e in result.errors] == [MALFORMED_SCOPE], (config, legacy)
            assert config_of(result) == config and not result.touched, config
    problems = task_convert.scope_rule_problems(STORE_LEGACY['scopeFromPaths'], task_convert._index_schema(schema))
    assert problems == [
        f'{"field" if member == "containers" else "from"} {member!r} declares a default, which the scope check cannot see'
    ]

    # An empty default is no value, and leaves the rule well formed
    next(p for p in schema['properties'] if p['name'] == member)['default'] = []
    result = convert_pipeline(pipe({'include': ['beta/x']}, provider='store'), _store_with(schema, STORE_LEGACY))
    assert not result.errors and config_of(result)['containers'] == ['beta']


@pytest.mark.parametrize('dropped', ['containers', 'include', 'default.include', 'old.containers'])
def test_a_scope_rule_whose_array_is_dropped_refuses(dropped):
    # A dropped array would be removed before the check reads it, so the rule is malformed
    legacy = {**STORE_LEGACY, 'dropped': ['accountKey', dropped]}
    config = {'containers': ['alpha'], 'include': ['beta/x']}
    result = convert_pipeline(pipe(config, provider='store'), _store_with(STORE_SCHEMA, legacy))
    assert [e['message'] for e in result.errors] == [MALFORMED_SCOPE]
    assert config_of(result) == config and not result.touched


def test_a_derived_scope_longer_than_the_field_holds_is_refused_naming_the_limit():
    # R322: never left for the resolver to fail on later
    schema = copy.deepcopy(STORE_SCHEMA)
    next(p for p in schema['properties'] if p['name'] == 'containers')['maxItems'] = 2
    config = {'include': ['a/x', 'b/y', 'c/z']}
    result = convert_pipeline(pipe(config, provider='store'), _store_with(schema, STORE_LEGACY))
    assert [e['message'] for e in result.errors] == [
        'the include paths name 3 containers (a, b, c), more than the 2 containers holds: split the pipe, or name fewer'
    ]
    assert config_of(result) == config and not result.touched
    # As many as it holds is derived as before
    result = convert_pipeline(pipe({'include': ['a/x', 'b/y']}, provider='store'), _store_with(schema, STORE_LEGACY))
    assert not result.errors and config_of(result)['containers'] == ['a', 'b']


@pytest.mark.parametrize('member', ['field', 'from'])
def test_a_scope_rule_whose_field_or_from_is_a_list_is_refused_as_malformed(member):
    # R322: a list there was a TypeError in the conversion, not the malformed rule's error
    legacy = {**STORE_LEGACY, 'scopeFromPaths': {**STORE_LEGACY['scopeFromPaths'], member: ['containers']}}
    for config in ({'include': ['a/x']}, {'profile': 'x', 'include': ['a/x']}, {'accountKey': 'k', 'include': ['a/x']}):
        result = convert_pipeline(pipe(config, provider='store'), _store_with(STORE_SCHEMA, legacy))
        assert [e['message'] for e in result.errors] == [MALFORMED_SCOPE], config


def test_a_null_scope_rule_is_refused_for_an_empty_config_too():
    # R322: no paths to check, but the rule cannot be checked either; the same refusal as for any config
    legacy = {**STORE_LEGACY, 'scopeFromPaths': None}
    result = convert_pipeline(pipe({}, provider='store'), _store_with(STORE_SCHEMA, legacy))
    assert [e['message'] for e in result.errors] == [MALFORMED_SCOPE]
    # A well-formed rule with an empty config converts nothing, and says nothing
    result = convert_pipeline(pipe({}, provider='store'), _store_with(STORE_SCHEMA, STORE_LEGACY))
    assert not result.errors and not result.warnings and not result.touched


def test_a_current_config_with_nothing_to_drop_still_gets_its_warn_notices():
    # R322: legacy.warn reads current and old configs alike; this path used to drop the notice
    legacy = {**STORE_LEGACY, 'warn': [{'key': 'label', 'message': 'this pipe used the label {value}'}]}
    result = convert_pipeline(
        pipe({'label': 'prod', 'containers': ['a']}, provider='store'), _store_with(STORE_SCHEMA, legacy)
    )
    assert not result.errors
    assert [w['message'] for w in result.warnings] == ['this pipe used the label prod']


def test_a_dotted_key_dropped_in_exactly_that_form_passes_the_ci_check_its_group_gone():
    # R322: the check was too strict for a two-segment drop whose group the schema no longer has
    schema = {'capabilities': 0, 'params': [], 'properties': [{'name': 'label', 'path': 'label', 'type': 'string'}]}
    service = {'protocol': 'store://'}
    legacy = {
        'dropped': ['parameters.region', 'url'],
        'warn': [
            {'key': 'parameters.region', 'message': 'region {value}'},
            # A misspelt block with a bare drop is still a typo
            {'key': 'parametrs.url', 'message': 'url {value}'},
        ],
    }
    problems = _dotted_key_problems('store/services.json', legacy, service, lambda provider: schema)
    assert problems == [
        "store/services.json legacy.warn[1]: dotted key 'parametrs.url' is neither a schema path nor dropped by "
        'legacy.dropped'
    ]


def test_two_different_values_for_a_scope_array_are_refused():
    # A root key and a group member (or a renamed key) can land on the same array: the last
    # write won, so [] after [alpha] left no scope and [beta] was derived. Now refused
    outside = {'accountKey': 'k', 'containers': ['alpha'], 'include': ['beta/x']}
    renamed = {**STORE_LEGACY, 'renamed': {'buckets': 'containers', 'paths': 'include'}}
    for config, legacy, again in (
        ({**outside, 'parameters': {'containers': []}}, STORE_LEGACY, 'parameters.containers'),
        ({**outside, 'buckets': []}, renamed, 'buckets'),
        ({**outside, 'buckets': ['beta']}, renamed, 'buckets'),
        ({**outside, 'paths': ['alpha/x']}, renamed, 'paths'),
    ):
        result = convert_pipeline(pipe(config, provider='store'), _store_with(STORE_SCHEMA, legacy))
        field = 'include' if again == 'paths' else 'containers'
        assert [e['message'] for e in result.errors] == [
            f'the config sets {field} twice with different values (again from {again!r}): '
            'keep one, since the scope check reads only one'
        ], config
        assert config_of(result) == config and not result.touched, config

    # The same value twice is one value: it converts and is checked as usual
    config = {'accountKey': 'k', 'containers': ['alpha'], 'include': ['alpha/x'], 'buckets': ['alpha']}
    result = convert_pipeline(pipe(config, provider='store'), _store_with(STORE_SCHEMA, renamed))
    assert not result.errors and config_of(result) == {'containers': ['alpha'], 'include': ['alpha/x']}


@pytest.mark.parametrize('config', [{}, {'include': []}, {'include': ['', '/']}, {'parameters': {'account': 'a'}}])
def test_no_paths_derive_nothing(config):
    result, kept = _store(config)
    assert not result.errors and not result.touched
    assert 'containers' not in kept
    assert not any('reads the containers' in w['message'] for w in result.warnings)


def test_a_scope_is_derived_beside_the_dropped_keys_it_was_saved_with():
    result, kept = _store({'parameters': {'account': 'acct', 'accountKey': 'k'}, 'include': ['alpha/x']})
    assert not result.errors
    assert kept == {'parameters': {'account': 'acct'}, 'include': ['alpha/x'], 'containers': ['alpha']}
    assert [w['message'] for w in result.warnings] == [
        'removed parameters.accountKey, which store no longer takes; the rest of its config is kept as written',
        _derived('alpha'),
    ]


def test_a_refused_path_keeps_the_dropped_keys_too():
    # The component keeps its config as saved, as a failed conversion does
    config = {'parameters': {'account': 'acct', 'accountKey': 'k'}, 'containers': ['alpha'], 'include': ['beta/x']}
    result, kept = _store(config)
    assert len(result.errors) == 1 and kept == config and not result.touched


def test_deriving_a_scope_twice_changes_nothing():
    once, _ = _store({'include': ['beta/x', 'alpha']})
    twice = convert_pipeline(once.pipeline, lambda p: (STORE_SCHEMA, {'title': 'Store', 'legacy': STORE_LEGACY}))
    assert not twice.errors and not twice.touched and not twice.warnings
    assert twice.pipeline == once.pipeline


def test_a_named_segment_never_carries_what_could_be_a_secret():
    # A path is no secret, but what a warning or an error echoes goes through the legacy.warn redaction
    result, kept = _store({'include': ['token@host/x']})
    assert kept['containers'] == ['token@host']
    assert not any('token' in w['message'] for w in result.warnings)
    result, _ = _store({'include': ['user:secret@host/x']})
    assert len(result.errors) == 1
    assert not any('secret' in m['message'] for m in [*result.errors, *result.warnings])


#: What a component of a node whose scope rule is malformed is refused with.
MALFORMED_SCOPE = (
    'the legacy.scopeFromPaths rule of store is malformed, so the scope of its paths cannot be checked: '
    'the node must be fixed before this pipe converts'
)


def test_a_malformed_scope_rule_refuses_the_component():
    # A malformed rule means the scope cannot be checked (a node the node store serves is no
    # file CI reads): the component is refused and left as saved, paths or none (fail closed)
    for config in ({'include': ['alpha/x']}, {'include': []}, {'parameters': {'account': 'a'}}):
        for rule in (
            # An explicit null is a malformed rule, not an absent one (CI rejects it too)
            None,
            7,
            ['containers'],
            {'field': 'containers', 'from': 'include'},
            {'field': 'containers', 'from': 'include', 'message': 'names nothing'},
            {'field': 'nope', 'from': 'include', 'message': DERIVED},
            {'field': 'containers', 'from': '', 'message': DERIVED},
        ):
            result, kept = _store(config, scopeFromPaths=rule)
            assert [e['message'] for e in result.errors] == [MALFORMED_SCOPE], (config, rule)
            assert not result.touched and kept == config, (config, rule)


def test_a_scope_rule_that_names_no_root_array_refuses_and_never_writes():
    # Read against the schema: a field or a from that is a group member, no array, unknown,
    # the same array twice, or a rule with an unknown member never acts; the component is refused
    config = {'parameters': {'account': 'acct'}, 'label': 'l', 'include': ['alpha/x']}
    for rule in (
        {'field': 'account', 'from': 'include', 'message': DERIVED},
        {'field': 'label', 'from': 'include', 'message': DERIVED},
        {'field': 'containers', 'from': 'label', 'message': DERIVED},
        {'field': 'containers', 'from': 'parameters', 'message': DERIVED},
        {'field': 'include', 'from': 'include', 'message': DERIVED},
        {'field': 'containers', 'from': 'include', 'message': DERIVED, 'fields': 'containers'},
        # A grouped array: root_leaves holds it, but it is no root array, and deriving would
        # write a literal root key named "parameters.buckets"
        {'field': 'parameters.buckets', 'from': 'include', 'message': DERIVED},
        # A root array of numbers: the derived names would be written into it
        {'field': 'ports', 'from': 'include', 'message': DERIVED},
    ):
        result, kept = _store(config, scopeFromPaths=rule)
        assert [e['message'] for e in result.errors] == [MALFORMED_SCOPE], rule
        assert not result.touched and kept == config, rule
    # A from the schema does not declare is never read, even where the stored config holds it
    unknown = {'include': ['alpha/x'], 'paths': ['beta/y']}
    result, kept = _store(unknown, scopeFromPaths={'field': 'containers', 'from': 'paths', 'message': DERIVED})
    assert [e['message'] for e in result.errors] == [MALFORMED_SCOPE]
    assert not result.touched and kept == unknown
    # A node without the rule (the key absent) is never refused for it
    no_rule = {key: value for key, value in STORE_LEGACY.items() if key != 'scopeFromPaths'}
    result = convert_pipeline(
        pipe(config, provider='store'), lambda provider: (STORE_SCHEMA, {'title': 'Store', 'legacy': no_rule})
    )
    assert not result.errors and 'containers' not in config_of(result)
    # The well-formed rule derives
    result, kept = _store(config)
    assert not result.errors and kept['containers'] == ['alpha']


# =============================================================================
# legacy.stateKey: the old endpoint key a converted store node keeps (O14/A9)
# =============================================================================

S3_RULE = {'key': '{parameters.url}/{=accessKeyId}', 'store': '{parameters.url}', 'storeWhenEmpty': ['.amazonaws.com']}
AZURE_RULE = {
    'requires': ['parameters.accountName'],
    'key': '{parameters.accountName}/{parameters.endpointSuffix|blob.core.windows.net}',
    'store': '{parameters.accountName}.{parameters.endpointSuffix|blob.core.windows.net}',
}


def _pin(rule, config):
    """What a node with ``rule`` pins for its stored ``config``."""
    return task_convert._Component('n', 'n', {}, {'stateKey': rule}).state_key(config)


def test_a_slash_suffixed_azure_pin_reads_back_as_the_values_it_was_made_from():
    # The old schema took any endpointSuffix: one ending in a slash puts a slash inside the key's second value too
    config = {'parameters': {'accountName': 'acme', 'endpointSuffix': 'blob.core.windows.net/'}}
    pin = _pin(AZURE_RULE, config)
    assert pin is not None and pin['key'] == 'acme/blob.core.windows.net/'
    assert task_convert.pin_store(AZURE_RULE, pin) == pin['store']
    # The variable form has no store to choose between the readings, and two of them make this key with
    # different stores (acme + blob.core.windows.net/, acme/blob.core.windows.net + an empty suffix): refused
    assert task_convert.pin_store(AZURE_RULE, {'key': pin['key']}) is None
    # A slash-free suffix reads one way only, and the variable form takes its store
    plain = _pin(AZURE_RULE, {'parameters': {'accountName': 'acme', 'endpointSuffix': 'blob.core.windows.net'}})
    assert task_convert.pin_store(AZURE_RULE, {'key': plain['key']}) == plain['store']


def test_a_crafted_pin_key_is_refused_quickly():
    import time

    started = time.perf_counter()
    for key in ('a' + '/' * 2000 + '{', 'a' + '/' * 2000 + 'x}', '/' * 2040, 'a/' * 5000):
        assert task_convert.pin_store(AZURE_RULE, {'key': key, 'store': ['a.b']}) is None
        assert task_convert.pin_store(S3_RULE, {'key': key, 'store': ['a.b']}) is None
    assert time.perf_counter() - started < 2.0


def test_a_pin_key_longer_than_any_real_key_is_never_read():
    long_name = 'a' * (task_convert._PIN_KEY_MAX + 1)
    pin = _pin(AZURE_RULE, {'parameters': {'accountName': long_name}})
    assert pin is not None
    assert task_convert.pin_store(AZURE_RULE, pin) is None


def test_a_one_capture_pin_longer_than_the_bound_still_reads_back():
    # CodeRabbit T13 on #3745: an S3 url's base path has no length limit, and its one capture reads in one place,
    # so the bound on a search between captures never drops the key the conversion made from it
    pin = _pin(S3_RULE, {'parameters': {'url': 'https://minio.example.com/' + 'p' * 2100}})
    assert pin is not None and len(pin['key']) > task_convert._PIN_KEY_MAX
    assert task_convert.pin_store(S3_RULE, pin) == ['minio.example.com/' + 'p' * 2100]


def test_a_key_only_pin_whose_readings_reach_the_cap_takes_no_store():
    # CodeRabbit T22 on #3745: the walk stops at _PIN_DECODINGS_MAX readings, and the 65th of this key names
    # another store; a key-only pin resolves only when every reading was read
    rule = {'key': '{parameters.prefix}/{parameters.endpoint}', 'store': '{parameters.endpoint}'}
    key = 'v/' + 'east.example/' * 64 + 'west.example'
    assert len(key) <= task_convert._PIN_KEY_MAX
    assert task_convert.pin_store(rule, {'key': key}) is None
    # Fewer readings than the cap, all of one store: taken
    assert task_convert.pin_store(rule, {'key': 'v/east.example'}) == ['east.example']


def test_a_store_names_its_base_path_so_two_paths_on_one_host_are_two_stores():
    # CodeRabbit T24 on #3745: an S3 store off AWS may sit at a path; the pattern keeps it (trailing slashes and a
    # root path dropped, the host lower case), so /archive's pin never holds for /live
    assert task_convert.store_pattern('https://MinIO.example:9000/archive/') == 'minio.example:9000/archive'
    assert task_convert.store_pattern('https://minio.example:9000/') == 'minio.example:9000'
    assert task_convert.store_pattern('https://s3.us-east-1.amazonaws.com') == 's3.us-east-1.amazonaws.com'
    archive = _pin(S3_RULE, {'parameters': {'url': 'https://minio.example:9000/archive'}})
    assert archive is not None and archive['store'] == ['minio.example:9000/archive']
    assert task_convert.pin_store(S3_RULE, archive) == ['minio.example:9000/archive']
    assert not task_convert.store_holds('minio.example:9000/live', 'minio.example:9000/archive')
    assert task_convert.store_holds('minio.example:9000/archive', 'minio.example:9000/archive')


def test_a_saved_pin_with_a_trailing_dot_host_reads_back_as_the_same_store():
    # CodeRabbit T23 on #3745: a pin converted before store_pattern dropped a trailing dot saved the host with it;
    # it reads back as the host without, a port kept, and a .suffix entry is never widened
    for url, saved, now in (
        ('https://minio.example.com./', 'minio.example.com.', ['minio.example.com']),
        ('https://minio.example.com.:9000/', 'minio.example.com.:9000', ['minio.example.com:9000']),
    ):
        pin = _pin(S3_RULE, {'parameters': {'url': url}})
        assert pin is not None and pin['store'] == now
        assert task_convert.pin_store(S3_RULE, {'key': pin['key'], 'store': [saved]}) == now
    aws = _pin(S3_RULE, {'parameters': {}})
    assert aws is not None and aws['store'] == ['.amazonaws.com']
    assert task_convert.pin_store(S3_RULE, aws) == aws['store']
    assert task_convert.pin_store(S3_RULE, {'key': aws['key'], 'store': ['.amazonaws.com.']}) is None


@pytest.mark.parametrize('requires', [[1], [None], ['parameters.accountName', 2]])
def test_a_rule_whose_required_paths_are_not_text_makes_no_pin_and_raises_nothing(requires):
    rule = {**AZURE_RULE, 'requires': requires}
    component = task_convert._Component('n', 'n', {}, {'stateKey': rule})
    config = {'parameters': {'accountName': 'acme'}}
    assert component.state_key(config) is None
    assert component.state_key_deferred(config) is None
    assert component.state_key_unread(config) is None


@pytest.mark.parametrize(
    ('address', 'pattern'),
    [
        ('https://S3.us-east-1.amazonaws.com/', 's3.us-east-1.amazonaws.com'),
        ('http://127.0.0.1:9000', '127.0.0.1:9000'),
        ('https://minio.lan:443', 'minio.lan'),
        # A base path is part of the store (CodeRabbit T24 on #3745): the relay sends every request under it
        ('http://minio.lan:80/bucket/', 'minio.lan/bucket'),
        ('minio.internal:9000', 'minio.internal:9000'),
        ('acct.blob.core.windows.net', 'acct.blob.core.windows.net'),
        ('', ''),
        ('http://', ''),
        ('http://host:notaport', ''),
        ('https://[broken', ''),
        ('[broken', ''),
    ],
)
def test_a_store_address_is_compared_by_its_host_and_an_explicit_port(address, pattern):
    assert task_convert.store_pattern(address) == pattern


def test_the_pin_reads_the_old_values_as_written_and_leaves_the_connection_field_for_the_server():
    assert _pin(S3_RULE, {'parameters': {'url': 'https://minio.example.com/', 'accessKey': 'x'}}) == {
        'key': 'https://minio.example.com//{=accessKeyId}',
        'store': ['minio.example.com'],
    }
    # No url: the old node's default store, AWS
    assert _pin(S3_RULE, {'parameters': {'accessKey': 'x'}}) == {'key': '/{=accessKeyId}', 'store': ['.amazonaws.com']}
    # A default fills an absent value only; one written empty stays empty, as the old node read it
    assert _pin(AZURE_RULE, {'parameters': {'accountName': 'acct'}})['key'] == 'acct/blob.core.windows.net'
    assert _pin(AZURE_RULE, {'parameters': {'accountName': 'acct', 'endpointSuffix': 'x.cn'}})['key'] == 'acct/x.cn'


@pytest.mark.parametrize(
    ('rule', 'config'),
    [
        # A value the server could read as a placeholder (or an env reference) makes no key
        (S3_RULE, {'parameters': {'url': 'https://{=secretAccessKey}'}}),
        (S3_RULE, {'parameters': {'url': '${ROCKETRIDE_S3_URL}'}}),
        # A value that is no string
        (S3_RULE, {'parameters': {'url': 9000}}),
        # The old node refused to run without its account name, so it never ran
        (AZURE_RULE, {'parameters': {'accountKey': 'k'}}),
        (AZURE_RULE, {'parameters': {'accountName': ''}}),
        # Malformed rules
        ({**S3_RULE, 'extra': 1}, {'parameters': {}}),
        ({'key': '', 'store': ''}, {'parameters': {}}),
        ({'key': '/{=accessKeyId}', 'store': '{parameters.url}'}, {'parameters': {}}),
        ({**AZURE_RULE, 'requires': 'parameters.accountName'}, {'parameters': {'accountName': 'acct'}}),
        ('not a rule', {'parameters': {}}),
    ],
)
def test_no_pin_is_made_from_what_the_old_node_could_not_have_keyed_by(rule, config):
    assert _pin(rule, config) is None


def test_a_pin_the_old_values_cannot_make_is_noted_never_dropped_silently():
    """A value no run can fill gives no key: the conversion says so, so the full rescan is not a surprise."""
    worker = task_convert._Component('store_1', 'objstore', {}, {'stateKey': S3_RULE})
    for unreadable in ('https://{=secretAccessKey}', '${HOME}/s3', '${ROCKETRIDE_S3_URL}{x}'):
        converted, notes = task_convert._pinned({}, worker, {'parameters': {'url': unreadable}})
        assert 'stateKey' not in converted, unreadable
        assert len(notes) == 1, unreadable
        assert 'parameters.url' in notes[0] and 'scans its store in full once' in notes[0]
    # A pin it can make is noted by nothing
    converted, notes = task_convert._pinned({}, worker, {'parameters': {'url': 'https://minio.lan/'}})
    assert converted['stateKey']['store'] == ['minio.lan'] and notes == []
    # A config with no old key at all (the old node never ran) is noted by nothing either
    azure = task_convert._Component('store_1', 'azure', {}, {'stateKey': AZURE_RULE})
    converted, notes = task_convert._pinned({}, azure, {'parameters': {}})
    assert 'stateKey' not in converted and notes == []


def test_a_converted_pipeline_says_which_node_lost_its_endpoint_key():
    raw = {**RAW, 'legacy': {**LEGACY, 'stateKey': S3_RULE}}

    def with_rule(provider):
        return (SCHEMA, raw) if provider == 'chunker' else lookup(provider)

    result = convert_pipeline(pipe({'parameters': {'url': 'https://{=secretAccessKey}'}}), with_rule)
    assert 'stateKey' not in config_of(result)
    noted = [w for w in result.warnings if 'parameters.url' in w['message']]
    assert noted and noted[0]['id'] == 'chunker_1'


def test_a_pin_note_and_a_secure_notice_both_come_through_the_pin_note_last():
    """
    A conversion that strips an encrypted secret and keeps no endpoint key says both, in one order.

    The secure block's dropped key goes with its "removed" line and notice (#3761), and the pin's note follows them
    (#3745), as on every conversion path: the pin is read from the config once its secrets are settled.
    """
    raw = {**RAW, 'legacy': {**LEGACY, 'dropped': [*LEGACY['dropped'], 'apikey'], 'stateKey': S3_RULE}}

    def with_rule(provider):
        return (SCHEMA, raw) if provider == 'chunker' else lookup(provider)

    stored = {
        'parameters': {'url': 'https://{=secretAccessKey}'},
        'secureParameters': {'secure': ['apikey'], 'token': 'dGVzdA=='},  # gitleaks:allow
    }
    result = convert_pipeline(pipe(stored), with_rule)

    converted = config_of(result)
    assert 'secureParameters' not in converted and 'stateKey' not in converted
    messages = [w['message'] for w in result.warnings if w['id'] == 'chunker_1']
    removed = next(i for i, m in enumerate(messages) if m.startswith('removed') and 'apikey' in m)
    secure = next(i for i, m in enumerate(messages) if 'no longer holds apikey' in m)
    pin = next(i for i, m in enumerate(messages) if 'parameters.url' in m and 'scans its store in full once' in m)
    assert removed < secure < pin
    assert pin == len(messages) - 1


def test_an_old_url_set_from_a_variable_keeps_its_key_for_a_run_to_derive():
    """
    A url set from a ${ROCKETRIDE_*} variable keeps its pin, the variable kept for a run to fill (the parity ruling).

    A run fills it with the same substitution the old node's config had (resolve_pipeline_env), so while the value is
    unchanged the key is the old one, byte for byte; only a changed value gives a new key, as it did for the old node.
    """
    worker = task_convert._Component('store_1', 'objstore', {}, {'stateKey': S3_RULE})
    converted, notes = task_convert._pinned({}, worker, {'parameters': {'url': '${ROCKETRIDE_S3_URL}'}})
    # No store: a run derives it from the key it resolves, through the node's own rule
    assert converted['stateKey'] == {'key': '${ROCKETRIDE_S3_URL}/{=accessKeyId}'}
    assert len(notes) == 1
    assert 'parameters.url' in notes[0] and 'kept while' in notes[0] and 'changes' in notes[0]
    # Part of a url too
    converted, _ = task_convert._pinned({}, worker, {'parameters': {'url': 'https://${ROCKETRIDE_S3_HOST}:9000/'}})
    assert converted['stateKey'] == {'key': 'https://${ROCKETRIDE_S3_HOST}:9000//{=accessKeyId}'}
    # Azure's account name
    azure = task_convert._Component('store_1', 'azure', {}, {'stateKey': AZURE_RULE})
    converted, notes = task_convert._pinned({}, azure, {'parameters': {'accountName': '${ROCKETRIDE_AZURE_ACCOUNT}'}})
    assert converted['stateKey'] == {'key': '${ROCKETRIDE_AZURE_ACCOUNT}/blob.core.windows.net'}
    assert 'parameters.accountName' in notes[0]

    # Through the whole conversion
    raw = {**RAW, 'legacy': {**LEGACY, 'stateKey': S3_RULE}}

    def with_rule(provider):
        return (SCHEMA, raw) if provider == 'chunker' else lookup(provider)

    result = convert_pipeline(pipe({'parameters': {'url': '${ROCKETRIDE_S3_URL}'}}), with_rule)
    assert config_of(result)['stateKey'] == {'key': '${ROCKETRIDE_S3_URL}/{=accessKeyId}'}
    assert [w for w in result.warnings if 'kept while' in w['message']]


def test_a_kept_azure_suffix_from_a_variable_says_a_slash_in_it_is_refused_at_run_time(monkeypatch):
    # CodeRabbit T27 on #3745 (R507, stopgap): a suffix from a variable that holds a '/' reads back two ways, so the
    # run refuses the kept key; the notice said the key was kept whatever the value. It says what the run does
    from ai.modules.task import task_credentials

    azure = task_convert._Component('store_1', 'azure', {}, {'stateKey': AZURE_RULE})
    stored = {'parameters': {'accountName': 'acme', 'endpointSuffix': '${ROCKETRIDE_AZURE_SUFFIX}'}}
    converted, notes = task_convert._pinned({}, azure, stored)
    assert converted['stateKey'] == {'key': 'acme/${ROCKETRIDE_AZURE_SUFFIX}'}
    assert len(notes) == 1

    # The run's substitution of a slash-ended suffix: the key is refused, and the notice quotes that refusal
    logged = []
    monkeypatch.setattr(task_credentials, 'warning', logged.append)
    filled = {'key': converted['stateKey']['key'].replace('${ROCKETRIDE_AZURE_SUFFIX}', 'blob.core.windows.net/')}
    assert task_credentials.fill_state_key(filled, None, AZURE_RULE) is None
    assert len(logged) == 1
    assert "no '/'" in notes[0] and logged[0] in notes[0]

    # A slash-free suffix reads back one way: no refusal
    plain = {'key': converted['stateKey']['key'].replace('${ROCKETRIDE_AZURE_SUFFIX}', 'blob.core.windows.net')}
    assert task_convert.pin_store(AZURE_RULE, plain) == ['acme.blob.core.windows.net']

    # One capture (S3's url) reads one way whatever it holds: its notice is as before
    worker = task_convert._Component('store_1', 'objstore', {}, {'stateKey': S3_RULE})
    _, notes = task_convert._pinned({}, worker, {'parameters': {'url': '${ROCKETRIDE_S3_URL}'}})
    assert "no '/'" not in notes[0]


def test_the_well_formed_check_names_a_bad_state_key_rule():
    service = {'credentials': {'type': 's3'}}
    problems = _state_key_rule_problems(
        'x.json',
        {'stateKey': {'key': '{=secretAccessKey}', 'storeWhenEmpty': ['amazonaws.com'], 'requires': 'p', 'other': 1}},
        service,
    )
    assert any('unknown members' in problem for problem in problems)
    assert any('no store template' in problem for problem in problems)
    assert any('.suffix patterns' in problem for problem in problems)
    assert any('requires is not a list' in problem for problem in problems)
    assert any('{=secretAccessKey} is no plain field' in problem for problem in problems)
    assert _state_key_rule_problems('x.json', {'stateKey': S3_RULE}, service) == []


# ============================================================================
# legacy.doorScope (R7 §7.6): an old database scope rewritten as its door's word
# ============================================================================

#: The three RocketRide database nodes' shape: a scope string with its pattern (which the resolver does not
#: enforce, so an old value resolves), and a table
DOOR_SCHEMA = {
    'capabilities': 0,
    'params': [],
    'properties': [
        {'name': 'table', 'path': 'table', 'type': 'string', 'default': 'table'},
        {
            'name': 'scope',
            'path': 'scope',
            'type': 'string',
            'default': '@org',
            'pattern': '^(|@(?!(?:[Ss][Pp][Ee][Cc]|[Pp][Uu][Bb][Ll][Ii][Cc]|[Uu][Ss][Ee][Rr])$)[^@=/\\\\][^/\\\\]*)$',
        },
    ],
}

#: The block rocketride_sql, rocketride_vector and rocketride_graph declare
DOOR_LEGACY = {
    'selector': 'profile',
    'default': 'default',
    'profiles': {'default': {}},
    'dropped': [],
    'doorScope': {'scope': 'scope', 'target': 'target'},
}


def _door(config, **legacy):
    """Convert one door-node component; return (result, its config as it stands)."""

    def lookup_door(provider):
        if provider == 'rocketride_sql':
            return DOOR_SCHEMA, {'title': 'RocketRide SQL', 'legacy': {**DOOR_LEGACY, **legacy}}
        return None, None

    result = convert_pipeline(pipe(config, provider='rocketride_sql'), lookup_door)
    return result, result.pipeline['components'][0]['config']


@pytest.mark.parametrize(
    'old, word, meaning',
    [
        ('org', '@org', "the organization's database"),
        ('team', '@team', "the caller's default team"),
        ('user', '@me', "the caller's own database"),
        (' Team ', '@team', "the caller's default team"),
        ('ORG', '@org', "the organization's database"),
    ],
)
def test_an_old_scope_is_rewritten_as_its_word_with_one_warning(old, word, meaning):
    """Before, the value stayed and reached the door, which refuses a bare word; now the pipe is rewritten.

    The warning says what the new word names. It used to say "the database it reached", which is not so: the new
    words follow the caller (R49), where the old ones followed the run.
    """
    result, config = _door({'scope': old, 'table': 'w'})
    assert not result.errors and result.touched
    assert config == {'scope': word, 'table': 'w'}
    assert [w['message'] for w in result.warnings] == [
        f'rewrote scope {old.strip()!r} as {word!r} ({meaning}): the database door names a database by scope word alone'
    ]
    assert 'the database it reached' not in result.warnings[0]['message']


@pytest.mark.parametrize('empty', ['', '   '])
def test_an_empty_scope_is_the_org_database_it_always_was(empty):
    """The old nodes read ``config.get('scope') or 'org'``, so a stored empty scope was the org database.

    Fails before this change: the converter left ``''`` as it was, and the door read it as the unscoped door, the
    caller's own database (created empty), with no warning.
    """
    result, config = _door({'scope': empty, 'table': 't'})
    assert not result.errors and result.touched
    assert config == {'scope': '@org', 'table': 't'}
    assert [w['message'] for w in result.warnings] == [
        "rewrote scope '' as '@org' (the organization's database): the database door names a database by scope "
        'word alone'
    ]


def test_an_empty_scope_inside_the_profile_block_is_the_org_database_too():
    """The old shape's block value is read where it was stored, and the word written at the root."""
    result, config = _door({'profile': 'default', 'default': {'scope': '', 'table': 'w'}})
    assert not result.errors
    assert config == {'scope': '@org', 'table': 'w'}


def test_user_becomes_me_written_out_never_left_to_the_default():
    """An empty or absent scope would mean @org (the default) or the run's own: @me is written."""
    _, config = _door({'scope': 'user'})
    assert config == {'scope': '@me'}


def test_a_pipe_whose_only_old_sign_is_its_scope_converts():
    """The resolver does not hold the scope to its pattern, so scope='team' resolves as current: the rule finds it."""
    assert resolveConfig(DOOR_SCHEMA, {'scope': 'team'})['scope'] == 'team'
    result, config = _door({'scope': 'team'})
    assert config == {'scope': '@team'} and result.touched and len(result.warnings) == 1


def test_a_pipe_whose_only_old_sign_is_an_empty_target_loses_it_with_a_warning():
    """The old default target: no longer a setting, removed; the scope it sat beside is kept."""
    result, config = _door({'scope': '@team', 'target': ''})
    assert not result.errors and config == {'scope': '@team'}
    assert [w['message'] for w in result.warnings] == [
        'removed the empty target, which is no longer a setting: the database door names a database by scope word alone'
    ]


def test_an_old_scope_and_its_empty_target_go_together():
    """Both keys are rewritten in one warning."""
    result, config = _door({'scope': 'org', 'target': ''})
    assert config == {'scope': '@org'}
    assert len(result.warnings) == 1 and 'removed the empty target' in result.warnings[0]['message']


def test_a_team_target_converts_to_the_teams_id_form():
    """An old team scope with a team id as its target becomes =team/<tid>, which every door takes.

    Before: refused ("set scope to @<that team's name>"), the pipe left as saved.
    """
    result, config = _door({'scope': 'team', 'target': ' team-7 '})
    assert not result.errors and config == {'scope': '=team/team-7'}
    (warning,) = [w['message'] for w in result.warnings]
    assert "rewrote scope 'team' as '=team/team-7' (the team the target named)" in warning
    assert 'removed target, which the scope word now names' in warning


@pytest.mark.parametrize('target', ['a/b', '.hidden', '@research', '=team/x', 'a\\b'])
def test_a_team_target_no_scope_can_carry_is_refused_naming_the_fix(target):
    """An id account.roots.check_id refuses has no id form: the pipe stays as saved, the sentence names both fixes."""
    saved = {'scope': 'team', 'target': target}
    result, config = _door(saved)
    assert config == saved and not result.touched
    assert [e['message'] for e in result.errors] == [task_convert._DOOR_SCOPE_TEAM_TARGET.format(target=repr(target))]
    assert "=team/<that team's id> or @<that team's name>" in result.errors[0]['message']


def test_a_user_target_is_refused_another_persons_database_is_not_reachable():
    """R49, C16: no pipeline reaches another person's database; the sentence says what to set instead."""
    result, config = _door({'scope': 'user', 'target': 'u-42'})
    assert config == {'scope': 'user', 'target': 'u-42'}
    assert result.errors[0]['message'] == task_convert._DOOR_SCOPE_USER_TARGET.format(target="'u-42'")
    assert 'which no pipeline may reach' in result.errors[0]['message']


@pytest.mark.parametrize(
    'saved',
    [
        {'scope': 'org', 'target': 't-1'},
        {'target': 't-1'},
        {'scope': '', 'target': 't-1'},
        {'scope': ' ', 'target': 't-1'},
    ],
)
def test_a_target_beside_the_org_scope_is_refused(saved):
    """The old node never ran with one (the org database takes no target); refused, never dropped.

    An empty or blank scope is the org's too, so its target gets the org's sentence.
    """
    result, _ = _door(saved)
    assert result.errors[0]['message'] == task_convert._DOOR_SCOPE_ORG_TARGET.format(target="'t-1'")


def test_a_target_beside_a_scope_word_is_refused():
    """A target is no setting any more, whatever scope it sits beside."""
    result, _ = _door({'scope': '@Development', 'target': 't-1'})
    assert result.errors[0]['message'].startswith("target 't-1' is no longer a setting")


@pytest.mark.parametrize('config', [{'scope': '@team'}, {'table': 'w'}, {'scope': '@Data Science'}])
def test_a_current_pipe_is_left_untouched(config):
    """A word, and an absent scope (the schema's default, @org), are current: nothing changes.

    An empty scope is not here: the old nodes read it as the org's, so it is rewritten.
    """
    result, converted = _door(dict(config))
    assert converted == config and not result.touched and not result.errors and not result.warnings


def test_an_old_scope_inside_the_default_profile_block_is_read_and_moved_to_the_root():
    """The old shape stored the profile's values in its block; the rule reads it there and writes the word at the root."""
    result, config = _door({'profile': 'default', 'default': {'scope': 'team', 'table': 'w'}})
    assert not result.errors
    assert config == {'scope': '@team', 'table': 'w'}


@pytest.mark.parametrize(
    'saved, word',
    [
        ({'profile': 'default', 'default': {'scope': 'team', 'target': 'team-7'}, 'target': None}, '=team/team-7'),
        ({'profile': 'default', 'default': {'scope': 'team', 'target': 'team-7'}, 'scope': None}, '=team/team-7'),
        ({'profile': 'default', 'default': {'scope': 'team', 'target': 'team-7'}, 'target': ''}, '@team'),
    ],
)
def test_a_null_at_the_root_leaves_the_profile_blocks_value_as_the_old_merge_did(saved, word):
    """The old merge skipped a top-level null, so the block's value was the one the node ran with; '' still wins.

    Fails before this change: a top-level null target was read as the empty target, so the team the block named was
    dropped for the caller's default team; a top-level null scope refused the pipe as an org scope with a target.
    """
    result, config = _door(saved)
    assert not result.errors
    assert config == {'scope': word}


@pytest.mark.parametrize(
    'rule',
    [
        None,
        {'scope': 'scope'},
        {'scope': 'scope', 'target': 'target', 'more': 1},
        {'scope': 'missing', 'target': 'target'},
        {'scope': 'scope', 'target': 'table'},
        {'scope': 'scope', 'target': ''},
    ],
)
def test_a_malformed_door_scope_rule_refuses_the_component(rule):
    """The old scope cannot be read, so the component fails closed, an empty config included."""
    for config in ({'scope': 'team'}, {}):
        result, _ = _door(config, doorScope=rule)
        assert [e['message'] for e in result.errors] == [
            task_convert._MALFORMED_DOOR_SCOPE_RULE.format(provider='rocketride_sql')
        ]


def test_the_well_formed_check_reads_door_scope_rules_against_the_schema():
    """CI's check names a doorScope rule whose target is still a setting, or whose scope is no root string."""
    service = {'protocol': 'rocketride_sql://'}
    good = _door_scope_rule_problems('x.json', DOOR_LEGACY, service, {'rocketride_sql': DOOR_SCHEMA}.get)
    bad = _door_scope_rule_problems(
        'x.json', {'doorScope': {'scope': 'nope', 'target': 'table'}}, service, {'rocketride_sql': DOOR_SCHEMA}.get
    )
    assert good == []
    assert any("scope 'nope' is no string" in problem for problem in bad)
    assert any("target 'table' is still a setting" in problem for problem in bad)


# ============================================================================
# The RocketRide database and graph nodes' develop keys, on the definitions in this tree
# ============================================================================

#: The services file of each provider these tests read, under nodes/src/nodes: the nodes whose definitions carry the
#: develop keys' rules (legacy.dropped and legacy.clamped) in this tree.
_NODE_FILES = {
    'rocketride_sql': 'rocketride_sql/services.json',
    'rocketride_graph': 'rocketride_graph/services.json',
    'db_arango': 'graph_arango/services.json',
}


def _tree_definition(provider):
    """The resolved schema and raw definition of ``provider`` as this tree's services file declares it.

    Compiled by the engine under a name of its own (``_shipped``, the mirror name), so the test reads the
    definitions being changed, never the ones a built server registered, and an engine that ships the node
    (which refuses its name as a custom service) compiles it all the same.
    """
    if provider not in _NODE_FILES:
        return None, None
    return _shipped(provider)


def _tree_one(provider, config):
    pipeline = {
        'name': 'T',
        'project_id': 't',
        'components': [{'id': 'c1', 'provider': provider, 'name': 'C', 'config': config}],
    }
    result = convert_pipeline(pipeline, _tree_definition)
    return result, result.pipeline['components'][0]['config']


def _engine_resolves_custom_services():
    try:
        return _tree_definition('rocketride_graph')[0] is not None
    except Exception:
        return False


# Evaluated at collection, when the whole module (``_shipped`` among it) is defined
tree = pytest.mark.skipif(
    'not _engine_resolves_custom_services()', reason='the engine cannot compile a services file of this tree'
)

#: The SQL node that read tx_max_sessions, tx_idle_timeout and max_execute_rows undeclared on develop.
_SQL_NODES = ['rocketride_sql']

#: The develop transaction keys each SQL node read without declaring them, and a value for each.
_DEVELOP_TX_KEYS = {'tx_max_sessions': 5, 'tx_idle_timeout': 120}

#: The converter's clamp warning for a stored max_execute_rows of 30,000 (``task_convert._coerce``).
_CLAMPED = 'max_execute_rows: clamped 30000 to the maximum 25000'


def _shaped(stored, shape):
    """``stored`` as a current config, or as the old format's default-profile block."""
    return stored if shape == 'current' else {'profile': 'default', 'default': stored}


@tree
@pytest.mark.parametrize('provider', _SQL_NODES)
@pytest.mark.parametrize('shape', ['current', 'old'])
def test_the_develop_transaction_keys_are_dropped_with_a_warning_and_the_pipe_loads(provider, shape):
    """tx_max_sessions and tx_idle_timeout were read undeclared on develop: each goes, named; the rest stays."""
    result, config = _tree_one(provider, _shaped({**_DEVELOP_TX_KEYS, 'max_execute_rows': 1000}, shape))

    assert not result.errors
    assert config == {'max_execute_rows': 1000}
    schema, _raw = _tree_definition(provider)
    assert dict(resolveConfig(schema, config))['max_execute_rows'] == 1000
    messages = [w['message'] for w in result.warnings]
    for key, value in _DEVELOP_TX_KEYS.items():
        assert any(m.startswith(f'this pipe set {key} to {value}') for m in messages), (key, messages)
    assert not any('max_execute_rows' in m for m in messages)


#: The nodes whose legacy.clamped names max_execute_rows.
_CLAMPED_NODES = [*_SQL_NODES, 'rocketride_graph', 'db_arango']


@tree
@pytest.mark.parametrize('provider', _CLAMPED_NODES)
def test_each_shipped_clamped_rule_names_max_execute_rows_and_is_well_formed(provider):
    _schema, raw = _tree_definition(provider)
    assert raw['legacy']['clamped'] == ['max_execute_rows']
    assert _clamped_rule_problems(provider, raw['legacy'], raw, lambda name: _tree_definition(name)[0]) == []


@tree
@pytest.mark.parametrize('provider', _CLAMPED_NODES)
@pytest.mark.parametrize('shape', ['current', 'old'])
def test_a_max_execute_rows_past_25000_is_clamped_with_a_warning_in_either_format(provider, shape):
    """A value past the declared 25,000 becomes 25,000, named in the warning; the old format omits the default."""
    result, config = _tree_one(provider, _shaped({'max_execute_rows': 30000, 'max_attempts': 15}, shape))
    assert not result.errors and result.touched
    expected = {'max_execute_rows': 25000, 'max_attempts': 15} if shape == 'current' else {'max_attempts': 15}
    assert config == expected
    assert [w['message'] for w in result.warnings] == [_CLAMPED]
    schema, _raw = _tree_definition(provider)
    assert dict(resolveConfig(schema, config))['max_execute_rows'] == 25000
    again = convert_pipeline(result.pipeline, _tree_definition)
    assert not again.touched and not again.warnings
    # With the develop transaction keys beside it, on a SQL node, both rules apply
    if provider in _SQL_NODES:
        result, config = _tree_one(provider, _shaped({**_DEVELOP_TX_KEYS, 'max_execute_rows': 30000}, shape))
        assert not result.errors
        assert config == ({'max_execute_rows': 25000} if shape == 'current' else {})
        assert _CLAMPED in [w['message'] for w in result.warnings]


@tree
@pytest.mark.parametrize('provider', _CLAMPED_NODES)
def test_the_clamp_touches_only_the_listed_key_and_another_out_of_range_number_is_still_refused(provider):
    """max_attempts past its maximum is not listed: the converter leaves it as stored and the resolver refuses it."""
    result, config = _tree_one(provider, {'max_execute_rows': 30000, 'max_attempts': 50})
    assert not result.errors
    assert config == {'max_execute_rows': 25000, 'max_attempts': 50}
    assert [w['message'] for w in result.warnings] == [_CLAMPED]
    schema, _raw = _tree_definition(provider)
    with pytest.raises(rocketlib.ConfigError, match='max_attempts'):
        resolveConfig(schema, config)


def test_a_clamped_rule_reaches_only_root_numbers_with_a_bound():
    """The synthetic chunker: limit (a maximum of 20) is clamped; a branch leaf and an unknown name are skipped."""

    def lookup_clamped(provider):
        if provider == 'chunker':
            return SCHEMA, {**RAW, 'legacy': {**LEGACY, 'clamped': ['limit', 'label', 'nope']}}
        return None, None

    result = convert_pipeline(pipe({'strategy': 'token', 'limit': 25}), lookup_clamped)
    assert not result.errors and result.touched
    assert config_of(result) == {'strategy': 'token', 'limit': 20}
    assert [w['message'] for w in result.warnings] == ['limit: clamped 25 to the maximum 20']
    result = convert_pipeline(pipe({'strategy': 'token', 'limit': 20}), lookup_clamped)
    assert not result.touched and not result.warnings


@pytest.mark.parametrize('stored', [25.0, 1e5, json.loads('1e5'), float('inf')])
def test_a_whole_float_past_its_bound_is_clamped_as_an_integer(stored):
    # (Failing first: a whole float returned before the bounds were read, so 30000.0 or
    # 1e5 was not clamped and the resolver refused the pipe where 30000 was clamped)
    def lookup_clamped(provider):
        if provider == 'chunker':
            return SCHEMA, {**RAW, 'legacy': {**LEGACY, 'clamped': ['limit']}}
        return None, None

    result = convert_pipeline(pipe({'strategy': 'token', 'limit': stored}), lookup_clamped)
    assert not result.errors and result.touched
    assert config_of(result)['limit'] == 20 and isinstance(config_of(result)['limit'], int)
    assert len(result.warnings) == 1 and 'clamped' in result.warnings[0]['message']
    # In range, a whole float is the integer it names, with no warning
    result = convert_pipeline(pipe({'strategy': 'token', 'limit': 15.0}), lookup_clamped)
    assert not result.warnings


@pytest.mark.parametrize('stored', [25.5, 15.5, float('nan')])
def test_a_float_that_is_not_whole_is_never_clamped_on_an_integer_leaf(stored):
    # The pair: a value the clamp cannot make an integer is left as stored, for the resolver to refuse
    def lookup_clamped(provider):
        if provider == 'chunker':
            return SCHEMA, {**RAW, 'legacy': {**LEGACY, 'clamped': ['limit']}}
        return None, None

    result = convert_pipeline(pipe({'strategy': 'token', 'limit': stored}), lookup_clamped)
    assert not result.warnings
    assert not any('clamped' in w['message'] for w in result.warnings)


#: A schema with a root number of each kind the clamped check reads.
_CLAMP_SCHEMA = {
    'capabilities': 0,
    'params': [],
    'properties': [
        {'name': 'rows', 'path': 'rows', 'type': 'integer', 'default': 10, 'maximum': 100},
        {'name': 'floor', 'path': 'floor', 'type': 'number', 'default': 1.0, 'minimum': 0.5},
        {'name': 'loose', 'path': 'loose', 'type': 'integer', 'default': 3},
        {'name': 'label', 'path': 'label', 'type': 'string', 'default': 'x'},
    ],
}


@pytest.mark.parametrize(
    'rule, bad',
    [
        (['rows', 'floor'], []),
        (['rows', 'missing'], ["'missing'"]),
        (['label'], ["'label'"]),
        (['loose'], ["'loose'"]),
        (['rows', 7], ['7']),
    ],
)
def test_the_well_formed_check_names_a_clamped_key_that_is_missing_not_numeric_or_unbounded(rule, bad):
    service = {'protocol': 'clamp_node://'}
    problems = _clamped_rule_problems('x.json', {'clamped': rule}, service, {'clamp_node': _CLAMP_SCHEMA}.get)
    assert len(problems) == len(bad)
    for name, problem in zip(bad, problems):
        assert problem.startswith(f'x.json legacy.clamped: {name} is no numeric setting'), problem


@pytest.mark.parametrize('rule', [[], 'rows', {'rows': 1}, None])
def test_the_well_formed_check_refuses_a_clamped_rule_that_is_no_list_of_names(rule):
    problems = _clamped_rule_problems('x.json', {'clamped': rule}, {'protocol': 'c://'}, {'c': _CLAMP_SCHEMA}.get)
    assert problems == ['x.json legacy.clamped: not a non-empty list of key names']


@tree
@pytest.mark.parametrize('provider', _CLAMPED_NODES)
def test_a_max_execute_rows_within_25000_is_kept_as_written(provider):
    result, config = _tree_one(provider, {'max_execute_rows': 1000})
    assert not result.touched and not result.errors and not result.warnings and config == {'max_execute_rows': 1000}


@tree
@pytest.mark.parametrize('provider', _SQL_NODES)
def test_a_stored_max_execute_rows_of_1000_caps_what_execute_returns(provider):
    """The resolved 1,000 is the node's execute cap, applied as on develop.

    ``execute_settings`` reads it; ``shape_execute_result`` returns a result of 1,000 rows whole and fails one of
    1,001 rather than cutting it.
    """
    import sqlalchemy

    from ai.common.database.db_connection import shape_execute_result
    from ai.common.database.db_global_base import execute_settings

    schema, _raw = _tree_definition(provider)
    _allowed, cap = execute_settings(resolveConfig(schema, {'max_execute_rows': 1000}))
    assert cap == 1000
    assert execute_settings(resolveConfig(schema, {}))[1] == 25000

    engine = sqlalchemy.create_engine('sqlite://')
    with engine.connect() as conn:
        count = 'WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < {}) SELECT i FROM n'
        whole = shape_execute_result(conn.exec_driver_sql(count.format(1000)), cap)
        assert whole is not None and len(whole['rows']) == 1000
        assert shape_execute_result(conn.exec_driver_sql(count.format(1001)), cap) is None


@tree
@pytest.mark.parametrize('provider', ['rocketride_graph'])
@pytest.mark.parametrize('attempts', [11, 15, 20])
def test_max_attempts_takes_11_to_20_again_unclamped(provider, attempts):
    """The maximum of 20 develop had: the resolver takes it, the converter keeps it, the node runs it as stored."""
    from ai.common.graph.graph_global_base import max_validation_attempts

    schema, _raw = _tree_definition(provider)
    assert dict(resolveConfig(schema, {'max_attempts': attempts}))['max_attempts'] == attempts
    for stored in ({'max_attempts': attempts}, {'profile': 'default', 'default': {'max_attempts': attempts}}):
        result, config = _tree_one(provider, stored)
        assert not result.errors and not result.warnings and config == {'max_attempts': attempts}
    assert max_validation_attempts({'max_attempts': attempts}) == attempts
    with pytest.raises(rocketlib.ConfigError, match='max_attempts'):
        resolveConfig(schema, {'max_attempts': 21})


# =============================================================================
# A dropped key the pipe holds encrypted (secureParameters, D20/D22)
#
# The engine's encrypt moves every "secret": true value into the config's
# secureParameters block and its decrypt restores every path the block lists
# before the node starts, so a key dropped while a pipe held it encrypted came
# back at the run. These run the real engine round trip: the block is written
# by validatePipeline (the encrypt) and read back by resolveSecureParameters
# (the decrypt a start runs), over node schemas compiled from this tree's own
# services files, so they hold whatever catalog the engine was started with.
# =============================================================================

#: What the shipped definitions are compiled under: a name of their own, so a catalog that
#: serves another tree's definition of the same node is never asked.
_MIRROR = '_convert_mirror'


def _service_files() -> dict:
    """Every shipped services file, by the provider its ``protocol`` names."""
    strip_jsonc = _strip_jsonc()
    found = {}
    for path in sorted((REPO / 'nodes' / 'src' / 'nodes').glob('*/services*.json')):
        service = json.loads(strip_jsonc(path.read_text(encoding='utf-8')))
        protocol = service.get('protocol') if isinstance(service, dict) else None
        if isinstance(protocol, str) and protocol.endswith('://'):
            found[protocol[: -len('://')]] = service
    return found


def _renamed_back(props, mirror: str, name: str) -> None:
    """Give a compiled constant the node's own name back where the mirror's name was stamped (``type``)."""
    for prop in props if isinstance(props, list) else []:
        if not isinstance(prop, dict):
            continue
        if prop.get('type') == 'constant' and prop.get('default') == mirror:
            prop['default'] = name
        _renamed_back(prop.get('properties'), mirror, name)
        for body in (prop.get('enum') or {}).values() if isinstance(prop.get('enum'), dict) else []:
            _renamed_back(body.get('properties') if isinstance(body, dict) else None, mirror, name)


def _compiled(services: dict) -> dict:
    """
    The resolved schema of each shipped services file, as the engine compiles it.

    Args:
        services: ``provider -> services file`` (``_service_files``).

    Returns:
        ``provider -> (resolved schema, the services file)``, the pair the converter's lookup gives.
    """
    mirrors = []
    for name, service in services.items():
        mirror = {key: value for key, value in service.items() if key not in ('icon', 'credentials')}
        mirror['protocol'] = f'{name}{_MIRROR}://'
        mirrors.append(mirror)
    listed = rocketlib.IJson.toDict(rocketlib.getServiceDefinitions(mirrors, True))['services']
    compiled = {}
    for name, service in services.items():
        entry = listed[f'{name}{_MIRROR}']
        schema = {key: entry[key] for key in ('properties', 'params', 'capabilities') if key in entry}
        _renamed_back(schema.get('properties'), f'{name}{_MIRROR}', name)
        compiled[name] = (schema, service)
    return compiled


def _shipped(provider: str):
    """``(resolved schema, services file)`` of one shipped node, compiled from this tree's file."""
    return _compiled({provider: _service_files()[provider]})[provider]


def _sealed(values: dict) -> dict:
    """
    The ``secureParameters`` block the engine's encrypt writes for ``values``, each a ``"secret": true`` setting.

    The node before its conversion, as far as the encrypt reads it: every key
    a secret at its own path, the path it is registered and listed by.
    """
    service = {
        'title': 'Sealed',
        'protocol': 'convert_sealed://',
        'classType': ['data'],
        'capabilities': [],
        'register': 'filter',
        'node': 'python',
        'path': 'nodes.tool_notion',
        'prefix': 'convert_sealed',
        'lanes': {},
        'propertyDefinitions': {
            f'convert_sealed.{key}': {'type': 'string', 'title': key, 'secret': True} for key in values
        },
        'properties': [f'convert_sealed.{key}' for key in values],
    }
    component = {'id': 'c1', 'provider': 'convert_sealed', 'config': dict(values)}
    validated = rocketlib.IJson.toDict(rocketlib.validatePipeline({'component': component}, [service]))
    block = validated['component']['config']['secureParameters']
    assert sorted(block['secure']) == sorted(values) and block['token'], 'the engine encrypted every key'
    return block


def _at_start(provider: str, config: dict) -> dict:
    """The node's raw config at a run: the engine's decrypt, which restores every path the block lists."""
    pipeline = {'components': [{'id': 'c1', 'provider': provider, 'config': copy.deepcopy(config)}]}
    return rocketlib.IJson.toDict(rocketlib.resolveSecureParameters(pipeline))['components'][0]['config']


def _converted(provider: str, config: dict):
    """The conversion of a one-component pipe of ``provider`` storing ``config``, by its shipped definition."""
    schema, service = _shipped(provider)
    result = convert_pipeline(pipe(config, provider=provider), lambda name: (schema, service))
    return result, config_of(result)


#: What landing_ai_extract requires beside its key.
SCHEMA_FILE = '{"type":"object","properties":{"total":{"type":"number"}}}'

#: The notice a component gets when the whole block went.
LANDING_NOTICE = (
    'landing_ai_extract no longer holds api_key: make a landing_ai connection with that key and choose it for '
    'this node (Settings > Agent Connections), and rotate the key if this pipe was shared'
)


def test_a_landing_ai_pipe_saved_with_its_key_encrypted_breaks_at_start_until_converted():
    """landing_ai reads self.config: the restored key was an unknown config key, and the pipe failed to start."""
    schema, _ = _shipped('landing_ai_extract')
    stored = {'schema_file': SCHEMA_FILE, 'secureParameters': _sealed({'api_key': 'sk-landing-OLD'})}
    # Before: the block resolves as written, so nothing dropped the key; the decrypt restores it
    assert _resolves_as_written(schema, stored)
    with pytest.raises(rocketlib.ConfigError, match='unknown config key "api_key"'):
        resolveConfig(schema, _at_start('landing_ai_extract', stored))

    result, config = _converted('landing_ai_extract', stored)

    assert not result.errors and result.touched
    assert config == {'schema_file': SCHEMA_FILE}, 'the whole block went: no other secret is left in it'
    assert [w['message'] for w in result.warnings] == [
        'removed api_key, which landing_ai_extract no longer takes; the rest of its config is kept as written',
        LANDING_NOTICE,
    ]
    # After: nothing to restore, and the node's own resolve accepts it
    assert _at_start('landing_ai_extract', config) == config
    assert dict(resolveConfig(schema, _at_start('landing_ai_extract', config)))['schema_file'] == SCHEMA_FILE
    assert 'sk-landing-OLD' not in json.dumps(result.as_body())


def _resolves_as_written(schema, config) -> bool:
    """Whether the resolver accepts ``config`` as stored (it skips the secureParameters block)."""
    return task_convert._resolves(schema, config) is None


def test_an_old_shape_landing_ai_pipe_loses_its_encrypted_key_too():
    """The old profile shape converts the old way, and the block it carried is stripped as the current one is."""
    stored = {'profile': 'default', 'secureParameters': _sealed({'api_key': 'sk-landing-OLD'})}
    result, config = _converted('landing_ai_extract', stored)

    assert not result.errors and result.touched
    assert 'secureParameters' not in config and config['schema_file'].startswith('{"type":"object"')
    messages = [w['message'] for w in result.warnings]
    assert 'removed api_key, which landing_ai_extract no longer takes' in messages
    assert messages[-1] == LANDING_NOTICE
    assert _at_start('landing_ai_extract', config) == config


def test_a_notion_pipe_saved_with_its_key_encrypted_no_longer_hands_it_to_the_node():
    """tool_notion never reads self.config: the restored key sat in its raw config, unchecked, at every run."""
    stored = {'secureParameters': _sealed({'apikey': 'secret_notion-OLD'})}
    # Before: the decrypt puts the old secret into the config the node is handed
    assert _at_start('tool_notion', stored) == {'apikey': 'secret_notion-OLD'}

    result, config = _converted('tool_notion', stored)

    assert not result.errors and result.touched
    assert config == {}
    assert [w['message'] for w in result.warnings] == [
        'removed apikey, which tool_notion no longer takes; the rest of its config is kept as written',
        'tool_notion no longer holds apikey: make a notion connection with that key and choose it for this node '
        '(Settings > Agent Connections), and rotate the key if this pipe was shared',
    ]
    assert _at_start('tool_notion', config) == {}, 'nothing is decrypted into the node'
    assert 'secret_notion-OLD' not in json.dumps(result.as_body())


#: A node with two secrets, one of them dropped: its block must stay for the other.
KEPT_SCHEMA = {
    'capabilities': 0,
    'params': [],
    'properties': [
        {'name': 'host', 'path': 'host', 'type': 'string'},
        {'name': 'password', 'path': 'password', 'type': 'string', 'secret': True},
    ],
}
KEPT_RAW = {'title': 'Kept', 'credentials': {'type': 'kept'}, 'legacy': {'dropped': ['apikey']}}


def test_a_block_that_still_holds_a_secret_the_node_has_keeps_it_and_loses_only_the_dropped_path():
    stored = {'host': 'h', 'secureParameters': _sealed({'apikey': 'sk-kept-OLD', 'password': 'pw-current'})}

    result = convert_pipeline(pipe(stored, provider='kept'), lambda name: (KEPT_SCHEMA, KEPT_RAW))
    config = config_of(result)

    assert not result.errors and result.touched
    assert config['secureParameters']['secure'] == ['password']
    assert config['secureParameters']['token'] == stored['secureParameters']['token'], 'ciphertext is never rewritten'
    assert [w['message'] for w in result.warnings] == [
        'removed apikey, which kept no longer takes; the rest of its config is kept as written',
        'kept no longer holds apikey: make a kept connection with that key and choose it for this node '
        '(Settings > Agent Connections), and rotate the key if this pipe was shared. The old value stays, '
        'encrypted and unused, in the stored pipe until the pipe is saved again',
    ]
    # Only the secret the node still has is restored, and the node's resolve accepts it
    restored = _at_start('kept', config)
    assert restored == {'host': 'h', 'password': 'pw-current'}
    assert dict(resolveConfig(KEPT_SCHEMA, restored))['password'] == 'pw-current'
    # Converting again changes nothing
    again = convert_pipeline(result.pipeline, lambda name: (KEPT_SCHEMA, KEPT_RAW))
    assert not again.touched and not again.warnings


def test_a_listed_path_the_node_still_declares_secret_is_never_stripped():
    # "password" is dropped by its short name elsewhere, yet the schema still declares it secret here
    config = {'secureParameters': {'secure': ['password', 'old.apikey'], 'token': 't'}}
    out, stripped = task_convert._strip_secure_paths(config, ['password', 'apikey'], {'password'})
    assert stripped == ['old.apikey'] and out['secureParameters'] == {'secure': ['password'], 'token': 't'}
    # A malformed block, or none, is left alone
    for config in ({}, {'secureParameters': 'x'}, {'secureParameters': {'secure': 'apikey', 'token': 't'}}):
        assert task_convert._strip_secure_paths(config, ['apikey'], set()) == (config, [])


def test_a_formerly_secret_setting_the_node_still_declares_keeps_the_block_and_its_value():
    """
    A setting the node still declares but no longer marks secret keeps its encrypted value: the block stays.

    Only the dropped key leaves the list; with no secret left, the block must still stay, or the
    still-declared setting would lose its value silently.
    """
    config = {'secureParameters': {'secure': ['apikey', 'region'], 'token': 't'}}
    out, stripped = task_convert._strip_secure_paths(config, ['apikey'], set(), {'region', 'host'})
    assert stripped == ['apikey']
    assert out['secureParameters'] == {'secure': ['region'], 'token': 't'}


def test_a_formerly_encrypted_selector_keeps_its_value():
    """
    A selector is a setting the node declares: an encrypted stored mode (remote) stays listed, never stripped.

    Stripping it would make the run use the selector's default (local) in place of the mode the pipe chose.
    """
    schema = {
        'capabilities': 0,
        'params': [],
        'properties': [
            {
                'name': 'mode',
                'path': 'mode',
                'type': 'string',
                'default': 'local',
                'enum': {
                    'local': {'properties': []},
                    'remote': {'properties': [{'name': 'host', 'path': 'remote.host', 'type': 'string'}]},
                },
            }
        ],
    }
    raw = {'title': 'Fixture', 'legacy': {'dropped': ['apikey']}}
    stored = {'secureParameters': {'secure': ['mode', 'apikey'], 'token': 'dGVzdA=='}}  # gitleaks:allow
    result = convert_pipeline(
        pipe(stored, provider='fixture_mode'), lambda p: (schema, raw) if p == 'fixture_mode' else (None, None)
    )

    assert result.errors == []
    assert config_of(result)['secureParameters'] == {'secure': ['mode'], 'token': 'dGVzdA=='}  # gitleaks:allow


#: A node that dropped its apikey (a connection holds it) and renamed its endpoint to url, a secret setting.
CARRY_SCHEMA = {
    'capabilities': 0,
    'params': [],
    'properties': [
        {'name': 'url', 'path': 'url', 'type': 'string', 'secret': True},
        {'name': 'region', 'path': 'region', 'type': 'string'},
    ],
}
CARRY_RAW = {'title': 'Fixture', 'legacy': {'dropped': ['apikey'], 'renamed': {'endpoint': {'to': 'url'}}}}


def _carry(stored):
    """Convert one fixture_carry component: ``(result, its warnings' messages)``."""
    result = convert_pipeline(
        pipe(stored, provider='fixture_carry'),
        lambda p: (CARRY_SCHEMA, CARRY_RAW) if p == 'fixture_carry' else (None, None),
    )
    return result, [entry['message'] for entry in result.warnings]


def test_an_encrypted_setting_the_node_still_has_elsewhere_is_named_apart_from_the_dropped_key():
    """
    Only the dropped key is named with a connection; each listed path the schema no longer declares is its own.

    endpoint went to url (legacy.renamed): its ciphertext cannot be moved there, so it is asked for again by its
    new name; old.pass is mapped nowhere, so it is asked for only if the node still needs it. Neither is a key
    a connection holds now.
    """
    stored = {'secureParameters': {'secure': ['apikey', 'endpoint', 'old.pass'], 'token': 'dGVzdA=='}}  # gitleaks:allow
    result, messages = _carry(stored)

    assert result.errors == []
    assert 'secureParameters' not in config_of(result)
    assert messages == [
        'removed apikey, which fixture_carry no longer takes; the rest of its config is kept as written',
        'fixture_carry no longer holds apikey: make a fixture_carry connection with that key and choose it for this '
        'node (Settings > Agent Connections), and rotate the key if this pipe was shared',
        'endpoint could not be carried over: enter url again',
        'old.pass could not be carried over: if this node still needs it, enter it again',
    ]


def test_an_encrypted_setting_alone_gets_its_own_notice_and_no_connection_notice():
    stored = {'region': 'eu', 'secureParameters': {'secure': ['endpoint'], 'token': 'dGVzdA=='}}  # gitleaks:allow
    result, messages = _carry(stored)

    assert result.errors == []
    assert config_of(result) == {'region': 'eu'}
    assert messages == ['endpoint could not be carried over: enter url again']


@pytest.mark.parametrize(
    'listed, declared',
    [
        # An object leaf, encrypted whole, that the schema now declares as a group of settings
        (['auth'], {'auth.password', 'auth.user'}),
        # A setting of a group the schema now declares as one object leaf
        (['auth.password'], {'auth'}),
    ],
    ids=['now-a-group', 'now-inside-an-object'],
)
def test_a_listed_path_that_holds_or_sits_inside_a_declared_setting_keeps_its_value(listed, declared):
    """
    The engine restores a listed path whole, at its nesting: a value that holds, or sits in, a declared setting stays.

    Stripping it would lose the saved value (the password) though the node still takes it there.
    """
    config = {'secureParameters': {'secure': listed, 'token': 't'}}
    assert task_convert._strip_secure_paths(config, ['apikey'], set(), declared) == (config, [])


def test_a_listed_path_that_only_shares_a_declared_settings_prefix_still_goes():
    # authx is no container of auth.password, nor inside auth: it is an unknown key at a run
    config = {'secureParameters': {'secure': ['authx', 'auth'], 'token': 't'}}
    out, stripped = task_convert._strip_secure_paths(config, [], set(), {'auth.password'})
    assert stripped == ['authx'] and out['secureParameters'] == {'secure': ['auth'], 'token': 't'}


def test_only_a_drop_that_names_the_whole_path_removes_one_inside_a_declared_setting():
    # objstore's legacy.dropped names include.path, the old object shape of today's include array: it goes
    config = {'secureParameters': {'secure': ['include.path'], 'token': 't'}}
    assert task_convert._strip_secure_paths(config, ['include.path'], set(), {'include'}) == ({}, ['include.path'])
    # A drop by the last segment alone (an old flat password) leaves the object leaf's member with its value
    config = {'secureParameters': {'secure': ['auth.password'], 'token': 't'}}
    assert task_convert._strip_secure_paths(config, ['password'], set(), {'auth'}) == (config, [])


def test_a_declared_path_stays_listed_even_when_legacy_dropped_names_it_whole():
    """A path the schema declares exactly is never removed, whatever legacy.dropped says: it is a setting."""
    config = {'secureParameters': {'secure': ['password'], 'token': 't'}}
    assert task_convert._strip_secure_paths(config, ['password'], set(), {'password'}) == (config, [])


def test_a_kept_container_keeps_a_retired_member_sealed_inside_it_for_the_engine_to_drop():
    """
    A listed ``auth`` that holds the declared ``auth.user`` is kept whole, a retired ``auth.password`` inside it too.

    The converter cannot edit the ciphertext, and dropping ``auth`` would lose ``auth.user``, which the node still
    takes, so it keeps the value recoverable. What the decrypt does with such a listed name is the engine's: until it
    restores only the declared members (F47), F26 refuses it, naming the path. No shipped node has a secret object
    leaf today; this pins the converter's half so a change of it is seen.
    """
    config = {'secureParameters': {'secure': ['auth'], 'token': 't'}}
    assert task_convert._strip_secure_paths(config, ['auth.password'], set(), {'auth.user'}) == (config, [])


@pytest.mark.parametrize(
    'auth, listed',
    [
        (
            {
                'name': 'auth',
                'properties': [{'name': 'password', 'path': 'auth.password', 'type': 'string', 'secret': True}],
            },
            'auth',
        ),
        ({'name': 'auth', 'path': 'auth', 'type': 'object', 'secret': True}, 'auth.password'),
    ],
    ids=['now-a-group', 'now-inside-an-object'],
)
def test_a_saved_pipe_whose_encrypted_setting_changed_shape_converts_with_its_value(auth, listed):
    schema = {'capabilities': 0, 'params': [], 'properties': [auth]}
    raw = {'title': 'Fixture', 'legacy': {'dropped': ['apikey']}}
    stored = {'secureParameters': {'secure': [listed], 'token': 'dGVzdA=='}}  # gitleaks:allow
    result = convert_pipeline(
        pipe(stored, provider='fixture_auth'), lambda p: (schema, raw) if p == 'fixture_auth' else (None, None)
    )

    assert result.errors == [] and result.warnings == []
    assert config_of(result) == stored


@pytest.mark.parametrize('entry', [{}, None, 3, ''])
def test_a_malformed_secure_list_is_left_as_stored(entry):
    """A list with an entry that is no path is the engine's to diagnose: the converter neither raises nor rewrites."""
    config = {'secureParameters': {'secure': ['apikey', entry], 'token': 't'}}
    assert task_convert._strip_secure_paths(config, ['apikey'], set(), {'host'}) == (config, [])


def test_a_listed_path_the_node_no_longer_declares_goes_and_is_named():
    """A listed path neither declared nor dropped would be an unknown key at a run: it goes, named with the dropped."""
    config = {'secureParameters': {'secure': ['apikey', 'ghost.key'], 'token': 't'}}
    out, stripped = task_convert._strip_secure_paths(config, ['apikey'], set(), {'host'})
    assert stripped == ['apikey', 'ghost.key']
    assert 'secureParameters' not in out
    # With a still-declared setting listed beside it, the block stays without the unknown path
    config = {'secureParameters': {'secure': ['ghost.key', 'region'], 'token': 't'}}
    out, stripped = task_convert._strip_secure_paths(config, [], set(), {'region'})
    assert stripped == ['ghost.key'] and out['secureParameters'] == {'secure': ['region'], 'token': 't'}


def test_every_shipped_dropped_key_held_encrypted_is_stripped():
    """
    Every key a shipped node drops may have been a secret before its conversion: none may stay listed.

    For each services file with ``legacy.dropped``, each dropped key (bare, and
    in the old default profile's block) is listed in a stored block the engine
    sealed; the converted config lists none of them, unless the node still
    declares that path secret.
    """
    services = {
        name: service
        for name, service in _service_files().items()
        if isinstance(service.get('legacy'), dict) and service['legacy'].get('dropped')
    }
    compiled = _compiled(services)
    problems = []
    for name, (schema, service) in sorted(compiled.items()):
        legacy = service['legacy']
        kept = task_convert._Component(name, name, schema, legacy).secret_paths()
        paths = set()
        for key in legacy['dropped']:
            if not isinstance(key, str):
                continue
            paths.add(key)
            if '.' not in key and isinstance(legacy.get('default'), str):
                paths.add(f'{legacy["default"]}.{key}')
        paths -= kept
        if not paths:
            continue
        stored = {'secureParameters': {'secure': sorted(paths), 'token': 'sealed'}}
        result = convert_pipeline(pipe(stored, provider=name), lambda provider: (schema, service))
        left = (config_of(result).get('secureParameters') or {}).get('secure') or []
        if result.errors or set(left) & paths:
            problems.append(f'{name}: errors {result.errors}, still listed {sorted(set(left) & paths)}')
    assert len(compiled) > 50, 'the shipped nodes with dropped keys were read'
    assert problems == []


#: The key a landing_ai pipe stored before the node's conversion, which no reply may ever hold.
LANDING_KEY = 'sk-landing-PLAINTEXT-7f3a'


def _landing_doors(monkeypatch):
    """
    The server's doors reading landing_ai_extract by this tree's definition: converter, resolver, credentials, engine.

    The engine is handed the definition as a custom service only when its own
    catalog does not carry the node (a custom service may not repeat one).
    """
    from ai.modules.task import node_store
    from ai.modules.task.commands import cmd_misc

    schema, service = _shipped('landing_ai_extract')
    carried = rocketlib.getServiceSchema('landing_ai_extract') is not None

    def lookup(provider):
        return (schema, service) if provider == 'landing_ai_extract' else (None, None)

    base = rocketlib.getServiceDefinition
    monkeypatch.setattr(task_convert, 'default_schema_lookup', lookup)
    monkeypatch.setattr(cmd_misc, 'node_schema', lambda provider: lookup(provider)[0])
    monkeypatch.setattr(node_config, 'node_schema', lambda provider: lookup(provider)[0])
    monkeypatch.setattr(
        rocketlib,
        'getServiceDefinition',
        lambda provider: copy.deepcopy(service) if provider == 'landing_ai_extract' else base(provider),
    )
    mirror = {key: value for key, value in service.items() if key not in ('icon', 'credentials')}
    monkeypatch.setattr(node_store, 'custom', lambda: [] if carried else [copy.deepcopy(mirror)])


def _landing_stored() -> dict:
    """A landing_ai pipe as it was saved before the conversion: its key in the engine's sealed block."""
    config = {'schema_file': SCHEMA_FILE, 'secureParameters': _sealed({'api_key': LANDING_KEY})}
    return {
        'name': 'Extract',
        'project_id': 'extract',
        'components': [{'id': 'extract_1', 'provider': 'landing_ai_extract', 'name': 'Extract', 'config': config}],
    }


async def _validated(pipeline: dict) -> dict:
    """The body rrext_validate answers for ``pipeline``, through the handler itself (no session: no keyring)."""
    from ai.modules.task.commands.cmd_misc import MiscCommands

    conn = MiscCommands.__new__(MiscCommands)
    conn._account_info = None
    conn._server = MagicMock()
    conn._connection_id = 1
    conn.build_response = MagicMock(side_effect=lambda request, body=None: {'type': 'response', 'body': body})
    conn.debug_message = MagicMock()
    conn.verify_permission = MagicMock()
    reply = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': copy.deepcopy(pipeline)}})
    return reply['body']


@pytest.mark.asyncio
async def test_validate_never_answers_a_stored_pipes_dropped_key_in_plaintext(monkeypatch):
    """
    The validate door converts before the engine's round trip (decrypt, validate, encrypt).

    The decrypt restores every listed path and the encrypt seals only what the
    node still marks secret, so a dropped key left in the block came back in
    plain text in the reply; converted first, nothing of it is there.
    """
    _landing_doors(monkeypatch)
    stored = _landing_stored()

    body = await _validated(stored)

    assert LANDING_KEY not in json.dumps(body), 'the stored key is nowhere in the reply'
    # The engine's echo of what it validated: its encrypt may write a block of its own, never listing the key
    converted = body['converted']['components'][0]['config']
    assert 'api_key' not in converted and 'api_key' not in (converted.get('secureParameters') or {}).get('secure', [])
    assert LANDING_NOTICE in [entry['message'] for entry in body['conversion']]
    # Answered as a pipe saved after the conversion is: the same errors, none of them the key's
    fresh = copy.deepcopy(stored)
    fresh['components'][0]['config'] = {'schema_file': SCHEMA_FILE}
    assert body.get('errors') == (await _validated(fresh)).get('errors')

    # The same reply with the block carried as stored (the converter before this fix): the key in plain text
    monkeypatch.setattr(task_convert, '_strip_secure_paths', lambda config, *rules: (dict(config), []))
    assert LANDING_KEY in json.dumps(await _validated(stored)), 'the round trip this guards against'


@pytest.mark.asyncio
async def test_a_stored_pipe_with_its_dropped_key_encrypted_validates_and_starts(monkeypatch):
    """The doors in a start's order: conversion, the config and credential checks, the decrypt, the node's resolve."""
    from ai.modules.task.task_credentials import check_credentials
    from ai.modules.task.task_server import _require_converted

    from ai.modules.task.commands import cmd_misc

    _landing_doors(monkeypatch)
    stored = _landing_stored()
    # As stored, the decrypt restores the key and the node's resolve refuses it: the start failed
    raw = rocketlib.IJson.toDict(rocketlib.resolveSecureParameters(copy.deepcopy(stored)))
    with pytest.raises(rocketlib.ConfigError, match='unknown config key "api_key"'):
        node_config.resolve_node_config('landing_ai_extract', raw['components'][0]['config'])

    # The start door's conversion; the validate door's config and credential checks on what it gives
    started = _require_converted(copy.deepcopy(stored))
    components = started.pipeline['components']
    assert started.touched and components[0]['config'] == {'schema_file': SCHEMA_FILE}
    assert cmd_misc._config_errors(components) == []
    # The credential checks read the node's credentials block, never the config's: the converted
    # pipe is checked exactly as one saved after the conversion (with no block) is
    fresh = [{**components[0], 'config': {'schema_file': SCHEMA_FILE}}]
    assert (await check_credentials(components)).errors == (await check_credentials(fresh)).errors

    # What the engine runs: nothing to restore, and the node's own resolve accepts it
    run = rocketlib.IJson.toDict(rocketlib.resolveSecureParameters(copy.deepcopy(started.pipeline)))
    config = run['components'][0]['config']
    assert config == {'schema_file': SCHEMA_FILE}
    assert node_config.resolve_node_config('landing_ai_extract', config)['schema_file'] == SCHEMA_FILE


# =============================================================================
# A conditional legacy.dropped entry (D15): a key dropped only where its when holds
# =============================================================================

#: The notice a pipe gets when its token went.
TOKEN_GONE = 'this pipe held a personal access token, which a connection holds now: choose one for the node'

#: tool_github's shape: a token under the pat branch, a credential map, and a per-call setting.
GITHUB_SCHEMA = {
    'capabilities': 0,
    'params': [{'field': 'defaultRepo'}],
    'properties': [
        {
            'name': 'authType',
            'path': 'authType',
            'type': 'string',
            'default': 'pat',
            'enum': {
                'pat': {'properties': [{'name': 'token', 'path': 'pat.token', 'type': 'string', 'secret': True}]},
                'app': {
                    'properties': [
                        {'name': 'appId', 'path': 'app.appId', 'type': 'string'},
                        {'name': 'privateKey', 'path': 'app.privateKey', 'type': 'string', 'secret': True},
                    ]
                },
            },
        },
        {
            'name': 'credentialMap',
            'path': 'credentialMap',
            'type': 'array',
            'secret': True,
            'item': {'name': 'repository', 'type': 'string'},
            'default': [],
        },
        {'name': 'defaultRepo', 'path': 'defaultRepo', 'type': 'string', 'default': ''},
    ],
}

#: Its legacy block: the token goes only where no credential map holds the credentials.
GITHUB_LEGACY = {
    'selector': 'profile',
    'default': 'default',
    'profiles': {
        'default': {
            'title': 'GitHub',
            'authType': 'pat',
            'token': '',
            'appId': '',
            'credentialMap': [],
            'defaultRepo': '',
        }
    },
    'dropped': [{'key': 'token', 'when': {'credentialMap': [None]}}],
    'warn': [{'key': 'token', 'message': TOKEN_GONE, 'secret': True}],
}

#: A credential map with one row.
MAP = ['acme/*']


def _github(config, **legacy):
    """Convert one tool_github-shaped component: (result, its config as it stands); ``legacy`` overrides members."""

    def lookup_github(provider):
        return (
            (GITHUB_SCHEMA, {'title': 'GitHub', 'legacy': {**GITHUB_LEGACY, **legacy}})
            if provider == 'tool_github'
            else (None, None)
        )

    result = convert_pipeline(pipe(config, provider='tool_github'), lookup_github)
    return result, result.pipeline['components'][0]['config']


def _messages(entries):
    return [entry['message'] for entry in entries]


def test_a_current_pat_pipe_with_a_map_keeps_its_token_as_today():
    config = {'pat': {'token': 'ghp_x'}, 'credentialMap': MAP}
    result, converted = _github(config)

    assert result.errors == [] and not result.touched
    assert converted == config
    assert TOKEN_GONE not in _messages(result.warnings)


def test_a_current_pipe_with_no_map_loses_its_token_with_the_notice():
    for map_value in ({}, {'credentialMap': []}):
        result, converted = _github({'pat': {'token': 'ghp_x'}, **map_value})

        assert result.errors == []
        assert converted == {'pat': {}, **map_value}
        assert _messages(result.warnings) == [
            'removed pat.token, which tool_github no longer takes in this configuration; '
            'the rest of its config is kept as written',
            TOKEN_GONE,
        ]


def test_an_old_profile_pipe_with_a_map_keeps_its_token_read_from_the_profile_block():
    # The map sits in the profile block, never at the root: the when reads the config as the old node did
    result, converted = _github({'profile': 'default', 'default': {'token': 'ghp_x', 'credentialMap': MAP}})

    assert result.errors == []
    assert converted == {'pat': {'token': 'ghp_x'}, 'credentialMap': MAP}
    assert TOKEN_GONE not in _messages(result.warnings)


def test_an_old_profile_pipe_with_no_map_loses_its_token_with_the_notice():
    result, converted = _github({'profile': 'default', 'default': {'token': 'ghp_x'}})

    assert result.errors == []
    assert converted == {}
    assert TOKEN_GONE in _messages(result.warnings)


def test_an_old_flat_pipe_reads_its_map_at_the_root():
    kept, kept_config = _github({'token': 'ghp_x', 'credentialMap': MAP})
    gone, gone_config = _github({'token': 'ghp_x'})

    assert kept.errors == [] and kept_config == {'pat': {'token': 'ghp_x'}, 'credentialMap': MAP}
    assert gone.errors == [] and gone_config == {} and TOKEN_GONE in _messages(gone.warnings)


def test_a_plain_dropped_entry_drops_its_key_everywhere_as_today():
    """D15: a plain string entry behaves exactly as before conditional entries existed."""
    worker = task_convert._Component('c', 'tool_github', GITHUB_SCHEMA, {**GITHUB_LEGACY, 'dropped': ['token', 'x']})
    assert worker.dropped == worker.always == {'token', 'x'} and worker.conditional == {}
    worker.settle_dropped({'credentialMap': MAP})
    assert worker.dropped == {'token', 'x'}

    plain = {'dropped': ['token']}
    # As before: a plain entry drops a key the schema has no place for, so a token the schema
    # still takes is placed in an old pipe, map or none, and a current one keeps it as written
    _, with_map = _github({'profile': 'default', 'default': {'token': 'ghp_x', 'credentialMap': MAP}}, **plain)
    _, without = _github({'profile': 'default', 'default': {'token': 'ghp_x'}}, **plain)
    current, as_written = _github({'pat': {'token': 'ghp_x'}}, **plain)
    assert with_map == {'pat': {'token': 'ghp_x'}, 'credentialMap': MAP}
    assert without == {'pat': {'token': 'ghp_x'}}
    assert not current.touched and as_written == {'pat': {'token': 'ghp_x'}}


def test_an_inactive_block_keeps_its_token_whatever_the_when_says():
    # M2: the app profile selected, a pat block left behind. A conditional key is dropped at the root
    # and in a block that takes effect, never from another mode's block, which keeps its settings
    legacy = {
        'profiles': {
            'default': GITHUB_LEGACY['profiles']['default'],
            'pat': {'title': 'PAT', 'authType': 'pat'},
            'app': {'title': 'App', 'authType': 'app'},
        }
    }
    _, kept = _github({'profile': 'app', 'app': {'appId': '7', 'credentialMap': MAP}, 'pat': {'token': 'x'}}, **legacy)
    _, gone = _github({'profile': 'app', 'app': {'appId': '7'}, 'pat': {'token': 'x'}}, **legacy)

    assert kept['pat'] == {'token': 'x'}
    assert gone['pat'] == {'token': 'x'}


def test_the_well_formed_check_reads_a_conditional_dropped_entry_against_the_schema(tmp_path):
    def services(node, dropped):
        _services(tmp_path, node, {'protocol': f'{node}://', 'legacy': {'dropped': dropped}})

    services('gh_good', ['apikey', {'key': 'token', 'when': {'credentialMap': [None], 'authType': ['pat', None]}}])
    services('gh_members', [{'key': 'token', 'when': {'credentialMap': [None]}, 'extra': 1}])
    services('gh_unknown_key', [{'key': 'apikey', 'when': {'credentialMap': [None]}}])
    services('gh_no_when', [{'key': 'token'}])
    services('gh_nested', [{'key': 'token', 'when': {'token': [None]}}])
    services('gh_param', [{'key': 'token', 'when': {'defaultRepo': [None]}}])
    services('gh_enum', [{'key': 'token', 'when': {'authType': ['oauth']}}])
    services('gh_shape', [{'key': 'token', 'when': {'credentialMap': [None, None]}}])
    services('gh_entry', [7])
    # A qualified key is the path of a setting one block deep: pat.token is, forgotten.token and pat.x.token are not
    services('gh_qualified', [{'key': 'pat.token', 'when': {'credentialMap': [None]}}])
    services('gh_qualifier', [{'key': 'forgotten.token', 'when': {'credentialMap': [None]}}])
    services('gh_deep', [{'key': 'pat.x.token', 'when': {'credentialMap': [None]}}])
    schemas = {node: GITHUB_SCHEMA for node in ('gh_good', 'gh_members', 'gh_unknown_key', 'gh_no_when')}
    schemas.update({node: GITHUB_SCHEMA for node in ('gh_nested', 'gh_param', 'gh_enum', 'gh_shape', 'gh_entry')})
    schemas.update({node: GITHUB_SCHEMA for node in ('gh_qualified', 'gh_qualifier', 'gh_deep')})

    report = '\n'.join(_refuse_rule_problems(tmp_path, schemas.get))

    for expected in (
        "gh_members/services.json legacy.dropped[0]: members ['extra', 'key', 'when'], not key and when",
        "gh_unknown_key/services.json legacy.dropped[0]: key 'apikey' is no setting of the schema",
        'gh_no_when/services.json legacy.dropped[0]: no when',
        'gh_nested/services.json legacy.dropped[0]: when names "token", which is not at the root',
        'gh_param/services.json legacy.dropped[0]: when names "defaultRepo", which is a parameter',
        'gh_enum/services.json legacy.dropped[0]: when gives "authType" \'oauth\', which is not one of its values',
        'gh_shape/services.json legacy.dropped[0]: when gives "credentialMap" no list of values',
        'gh_entry/services.json legacy.dropped[0]: neither a key nor {key, when}',
        "gh_qualifier/services.json legacy.dropped[0]: key 'forgotten.token' is not the path of a setting one block deep",
        "gh_deep/services.json legacy.dropped[0]: key 'pat.x.token' is not the path of a setting one block deep",
    ):
        assert expected in report, expected
    assert 'gh_good' not in report and 'gh_qualified' not in report, report


def test_a_malformed_conditional_entry_is_skipped_so_its_key_is_never_dropped():
    _, converted = _github(
        {'profile': 'default', 'default': {'token': 'ghp_x'}},
        dropped=[{'key': 'token', 'when': {'defaultRepo': [None]}}],
    )
    assert converted == {'pat': {'token': 'ghp_x'}}


def _shipped_legacy(node: str):
    """
    A shipped node's legacy block as its services file holds it, and its schema as the engine resolves it.

    The schema mirrors the engine's resolution of the node's one root selector
    (``model``): each branch's leaves at ``<branch>.<name>``, a definition
    name read from the file's own ``propertyDefinitions``, and every
    ``"param": true`` leaf listed in ``params``. No engine catalog is read.
    """
    service = json.loads(_strip_jsonc()((REPO / 'nodes' / 'src' / 'nodes' / node / 'services.json').read_text('utf-8')))
    definitions = service.get('propertyDefinitions') or {}
    params = []

    def leaf(spec, prefix):
        descriptor = dict(definitions[spec]) if isinstance(spec, str) else dict(spec)
        name = spec.rsplit('.', 1)[-1] if isinstance(spec, str) else descriptor['name']
        descriptor.update(name=name, path=f'{prefix}{name}')
        if descriptor.pop('param', False):
            params.append({'field': descriptor['path']})
        descriptor.pop('tool', None)
        return descriptor

    properties = []
    for prop in service['properties']:
        selector = leaf(prop, '')
        if isinstance(selector.get('enum'), dict):
            selector['enum'] = {
                branch: {**body, 'properties': [leaf(spec, f'{branch}.') for spec in body.get('properties') or []]}
                for branch, body in selector['enum'].items()
            }
        properties.append(selector)
    return {'capabilities': 0, 'params': params, 'properties': properties}, service['legacy']


def _services_schema(relative: str):
    """
    A shipped services file's legacy block, and its schema resolved from the files alone (no engine catalog).

    As the engine resolves it: a property definition by name (the file's own
    over core/services.common*.json, a ``base`` chain merged under its
    overrides), a group's members under the group, a selector's branch
    leaves under the branch, a leaf every branch names identically hoisted
    to the selector's level, and every ``"param": true`` leaf in ``params``.

    Args:
        relative: The services file under nodes/src/nodes.

    Returns:
        ``(schema, legacy)``.
    """
    strip_jsonc = _strip_jsonc()
    nodes = REPO / 'nodes' / 'src' / 'nodes'
    named = {}
    for path in sorted((nodes / 'core').glob('services.common*.json')):
        named.update(json.loads(strip_jsonc(path.read_text('utf-8'))).get('propertyDefinitions') or {})
    service = json.loads(strip_jsonc((nodes / relative).read_text('utf-8')))
    named.update(service.get('propertyDefinitions') or {})
    params = []

    # The engine's own "type": a constant naming the service
    named.setdefault('type', {'type': 'constant', 'default': service['protocol'].split(':')[0]})

    def resolve(spec):
        if isinstance(spec, str):
            found, name = dict(named[spec]), spec.rsplit('.', 1)[-1]
        else:
            found = dict(spec)
            name = found.get('name') or found['base'].rsplit('.', 1)[-1]
        while isinstance(found.get('base'), str):
            base = found.pop('base')
            found = {**named[base], **found}
        found['name'] = name
        found.pop('tool', None)
        return found

    def walk(specs, prefix, hoisted=(), level=''):
        out = []
        for spec in specs or []:
            prop = resolve(spec)
            if isinstance(prop.get('properties'), list) and not isinstance(prop.get('enum'), dict):
                prop['properties'] = walk(prop['properties'], f'{prefix}{prop["name"]}.')
                out.append(prop)
                continue
            # A leaf every branch names identically sits at its selector's level
            at = level if json.dumps(spec, sort_keys=True) in hoisted else prefix
            prop['path'] = f'{at}{prop["name"]}'
            if prop.pop('param', False) and {'field': prop['path']} not in params:
                params.append({'field': prop['path']})
            if isinstance(prop.get('enum'), dict):
                bodies = {branch: body or {} for branch, body in prop['enum'].items()}
                shared = set.intersection(
                    *(
                        {json.dumps(item, sort_keys=True) for item in body.get('properties') or []}
                        for body in bodies.values()
                    )
                )
                prop['enum'] = {
                    branch: {**body, 'properties': walk(body.get('properties'), f'{prefix}{branch}.', shared, prefix)}
                    for branch, body in bodies.items()
                }
            out.append(prop)
        return out

    properties = walk(service['properties'], '')
    return {'capabilities': 0, 'params': params, 'properties': properties}, service['legacy']


@pytest.mark.parametrize(
    'node, branch',
    [
        # The default branch of the root model selector; the legacy default profile is another name
        ('llm_minimax', 'MiniMax-M2'),
        ('llm_baidu_qianfan', 'ernie-4.5-turbo-128k'),
    ],
)
def test_a_shipped_refuse_rule_reads_the_blocks_it_read_before_conditional_drops(node, branch):
    """
    The default-branch reading is for notices of a dropped key alone (D15, widened by D29): refuse is unchanged.

    A current config that stores no model and holds a serverbase in the default branch's block
    is refused by nothing, exactly as before conditional legacy.dropped entries existed
    (3457096f03): that block is not one that takes effect for legacy.refuse. Its config is
    unchanged too. Since D29 the warn rule on serverbase, a key the node drops, also reads the
    default branch's block, so the notice naming the endpoint is ADDED: the one line this pin
    gained, and the only one.
    """
    schema, legacy = _shipped_legacy(node)
    assert not any(isinstance(entry, dict) for entry in legacy.get('dropped') or [])
    config = {branch: {'serverbase': 'https://llm.internal.example'}}

    def lookup_shipped(provider):
        return (schema, {'title': 'Shipped', 'legacy': legacy}) if provider == node else (None, None)

    result = convert_pipeline(pipe(copy.deepcopy(config), provider=node), lookup_shipped)

    assert result.errors == []
    endpoint = next(rule['message'] for rule in legacy['warn'] if rule['key'] == 'serverbase')
    assert result.warnings == [
        {
            'id': 'chunker_1',
            'message': f'removed {branch}.serverbase, which {node} no longer takes; '
            'the rest of its config is kept as written',
        },
        # D29: the notice for the dropped serverbase reads the default branch's block too
        {'id': 'chunker_1', 'message': endpoint.replace('{value}', 'https://llm.internal.example')},
    ]
    assert result.pipeline['components'][0]['config'] == {branch: {}}


@pytest.mark.parametrize('provider', ['tool_outlook_calendar', 'tool_outlook_mail', 'tool_word'])
def test_a_current_app_pipe_at_the_default_auth_type_is_told_its_tenant_and_client_id(provider):
    """
    D29: a current config that leaves authType at its default (service) keeps the app's settings under ``service``.

    Its tenant, client ID and secret are dropped (the connection holds them), and their warn rules read the default
    branch's block, so the notices name the tenant and the client ID (never the secret) the person needs to make the
    Microsoft 365 users connection. Before D29 these rules read only the blocks a stored selector names, so the keys
    went with no notice of their values. Only notices change: the config is the one it was.
    """
    schema, service = _shipped(provider)
    secret = 's3cr3t-value'
    stored = {
        'service': {
            'userPrincipalName': 'alice@contoso.com',
            'tenantId': 'contoso.onmicrosoft.com',
            'clientId': '11111111-2222-3333-4444-555555555555',
            'clientSecret': secret,
        }
    }
    result = convert_pipeline(
        pipe(stored, provider=provider), lambda p: (schema, service) if p == provider else (None, None)
    )

    assert result.errors == []
    messages = _messages(result.warnings)
    assert any('contoso.onmicrosoft.com' in message for message in messages), messages
    assert any('11111111-2222-3333-4444-555555555555' in message for message in messages), messages
    assert all(secret not in message for message in messages)
    assert config_of(result) == {'service': {'userPrincipalName': 'alice@contoso.com'}}


def test_a_key_the_active_profiles_qualified_entry_drops_is_never_placed_in_another_branch():
    """
    An old pipe's cloud.host goes, though the local branch has a host leaf of the same name (store_elasticsearch).

    The old cloud profile's host and port are that profile's: a qualified legacy.dropped entry names them, and
    they must never land in the local branch, where switching the selector later would point it at the cloud.
    """
    schema = {
        'capabilities': 0,
        'params': [],
        'properties': [
            {
                'name': 'deployment',
                'path': 'deployment',
                'type': 'string',
                'default': 'local',
                'enum': {
                    'local': {
                        'properties': [
                            {'name': 'host', 'path': 'local.host', 'type': 'string'},
                            {'name': 'port', 'path': 'local.port', 'type': 'number'},
                        ]
                    },
                    'cloud': {'properties': [{'name': 'index', 'path': 'cloud.index', 'type': 'string'}]},
                },
            }
        ],
    }
    legacy = {
        'selector': 'profile',
        'default': 'local',
        'profiles': {'local': {}, 'cloud': {}},
        'dropped': ['cloud.host', 'cloud.port'],
    }

    def lookup_fixture(provider):
        return (schema, {'title': 'Fixture', 'legacy': legacy}) if provider == 'fixture_store' else (None, None)

    old = {'profile': 'cloud', 'cloud': {'host': 'abc.es.example.cloud', 'port': 9243, 'index': 'docs'}}
    result = convert_pipeline(pipe(old, provider='fixture_store'), lookup_fixture)

    assert result.errors == []
    converted = config_of(result)
    assert converted.get('deployment') == 'cloud'
    assert 'abc.es.example.cloud' not in json.dumps(converted) and '9243' not in json.dumps(converted)
    assert 'host' not in (converted.get('local') or {}) and 'port' not in (converted.get('local') or {})


# ==== c45697ee60's pins: each shipped node with a profile-qualified legacy.dropped entry ===============


def _convert_shipped(relative: str, provider: str, config):
    """Convert one component of a shipped node, its schema and legacy block read from its services file."""
    schema, legacy = _services_schema(relative)

    def lookup_shipped(name):
        return (schema, {'title': 'Shipped', 'legacy': legacy}) if name == provider else (None, None)

    result = convert_pipeline(pipe(copy.deepcopy(config), provider=provider), lookup_shipped)
    return result.errors, result.warnings, config_of(result)


#: store_elasticsearch's notices for an Elastic Cloud Hosted pipe at abc.es.example.io:9243 with a key.
ES_NOTICES = [
    "this pipe's Elastic Cloud Hosted deployment was abc.es.example.io: choose an Elasticsearch connection to it in "
    'Settings > Agent Connections, its URL with https:// and the port this pipe used (9243 unless it named another)',
    "this pipe reached Elastic Cloud Hosted on port 9243: the Elasticsearch connection's URL names that port",
    "this pipe's Elastic Cloud API key was removed: give it (the Encoded value Kibana shows for the key) to the "
    'Elasticsearch connection chosen for this node',
    "if this pipe's API key for abc.es.example.io was the variable ROCKETRIDE_ELASTICSEARCH_APIKEY, give its value "
    'to that Elasticsearch connection: the pipe no longer reads the variable',
]


def test_pin_store_elasticsearch_drops_the_cloud_profiles_host_and_port():
    """
    BEFORE c45697ee60 (its check removed, the rest as now) the same pipe converted to
    {"profile": "cloud-hosted", "mode": "index", "self-managed": {"host": "abc.es.example.io", "port": 9243},
    "index": "docs"}, the same warnings, no error: the cloud host and port landed in the self-managed block, which
    the pipe does not select and so never read (the resolver flattens the selected branch only), but which a later
    switch to self-managed would read.
    """
    old = {
        'profile': 'cloud-hosted',
        'cloud-hosted': {'host': 'abc.es.example.io', 'port': 9243, 'apikey': 'K', 'index': 'docs', 'mode': 'index'},
    }
    errors, warnings, converted = _convert_shipped(
        'store_elasticsearch/services.elasticsearch.json', 'elasticsearch', old
    )

    assert errors == []
    assert [entry['message'] for entry in warnings] == ES_NOTICES
    assert converted == {'profile': 'cloud-hosted', 'mode': 'index', 'index': 'docs'}


def test_pin_store_elasticsearch_old_pipe_with_its_store_mode_fails_alike_before_and_after():
    """
    BEFORE c45697ee60: the same error, warnings and unchanged config. The old profile's own "mode" (the deployment
    type, "cloud-hosted") lands on the new "mode" leaf (vstore or index), and the store_mode the pipe holds renames
    to the default "vstore", which is not written: the converted config does not resolve.
    """
    old = {
        'profile': 'cloud-hosted',
        'cloud-hosted': {'host': 'abc.es.example.io', 'port': 9243, 'apikey': 'K', 'index': 'docs', 'store_mode': True},
    }
    errors, warnings, converted = _convert_shipped(
        'store_elasticsearch/services.elasticsearch.json', 'elasticsearch', old
    )

    assert [entry['message'] for entry in errors] == [
        "the converted config of elasticsearch does not resolve: \"mode\" must be one of ['vstore', 'index']"
    ]
    assert [entry['message'] for entry in warnings] == ES_NOTICES
    assert converted == old


@pytest.mark.parametrize(
    'old, messages, expected',
    [
        # BEFORE c45697ee60: identical (no branch has a tune leaf, so nothing could take it)
        (
            {'profile': 'album', 'album': {'tune': 3, 'maxDepth': 5}},
            ['removed album.tune, which scan_cropper no longer takes; the rest of its config is kept as written'],
            {'profile': 'album', 'album': {'maxDepth': 5}},
        ),
        ({'profile': 'album', 'tune': 3, 'maxDepth': 5}, [], {'album': {'maxDepth': 5}}),
    ],
)
def test_pin_scan_cropper_drops_a_profiles_tune(old, messages, expected):
    errors, warnings, converted = _convert_shipped('scan_cropper/services.json', 'scan_cropper', old)

    assert errors == []
    assert [entry['message'] for entry in warnings] == messages
    assert converted == expected


def test_pin_tool_google_workspace_drops_the_service_customer_id():
    """BEFORE c45697ee60: identical (its only profile is "default", which the qualified "service." entry never names)."""
    old = {
        'profile': 'default',
        'default': {'authType': 'service', 'customerId': 'C01', 'service': {'customerId': 'C02'}},
    }
    errors, warnings, converted = _convert_shipped('tool_google_workspace/services.drive.json', 'tool_drive', old)

    assert (errors, warnings, converted) == ([], [], {})


def test_pin_llm_qwen_reads_no_stale_block_of_its_default_branch():
    """
    M1: llm_qwen's default model branch, qwen-flash, is also an old profile name. An old pipe on qwen-max that still
    holds a qwen-flash block converts exactly as at 3457096f03 (the block is not read: no refusal, no notice);
    83df292822 refused it, reading the stale base_url.
    """
    for base_url in ('https://my-proxy.example/v1', 'https://dashscope-intl.aliyuncs.com/compatible-mode/v1'):
        old = {'profile': 'qwen-max', 'qwen-flash': {'base_url': base_url, 'region': 'intl'}, 'qwen-max': {}}
        errors, warnings, converted = _convert_shipped('llm_qwen/services.json', 'llm_qwen', old)

        assert errors == []
        assert [entry['message'] for entry in warnings] == [
            'removed qwen-flash.base_url, qwen-flash.region from the settings of a profile the pipe does not select '
            '(llm_qwen keeps no such setting there)'
        ]
        assert converted == {'model': 'qwen-max'}


# ==== M2 and L1: a conditional dropped key, read where the selected mode is =============================

#: store_elasticsearch's shape: a profile selector whose self-managed branch has the host, port and key.
ES_SCHEMA = {
    'capabilities': 0,
    'params': [],
    'properties': [
        {
            'name': 'profile',
            'path': 'profile',
            'type': 'string',
            'default': 'self-managed',
            'enum': {
                'self-managed': {
                    'properties': [
                        {'name': 'host', 'path': 'self-managed.host', 'type': 'string'},
                        {'name': 'port', 'path': 'self-managed.port', 'type': 'number'},
                        {'name': 'apikey', 'path': 'self-managed.apikey', 'type': 'string'},
                    ]
                },
                'cloud-hosted': {'properties': [{'name': 'index', 'path': 'cloud-hosted.index', 'type': 'string'}]},
                'cloud-serverless': {
                    'properties': [{'name': 'index', 'path': 'cloud-serverless.index', 'type': 'string'}]
                },
            },
        },
        {'name': 'storeMode', 'path': 'storeMode', 'type': 'boolean', 'default': False},
    ],
}

#: The reviewer's entries: host and port go in the cloud modes only.
CLOUD = ['cloud-hosted', 'cloud-serverless']
ES_LEGACY = {
    'selector': 'profile',
    'default': 'self-managed',
    'profiles': {'self-managed': {}, 'cloud-hosted': {}, 'cloud-serverless': {}},
    'dropped': [{'key': 'host', 'when': {'profile': CLOUD}}, {'key': 'port', 'when': {'profile': CLOUD}}],
    'renamed': {'store_mode': 'storeMode'},
}


def _es(config, **legacy):
    def lookup_es(provider):
        return (ES_SCHEMA, {'title': 'ES', 'legacy': {**ES_LEGACY, **legacy}}) if provider == 'es' else (None, None)

    result = convert_pipeline(pipe(copy.deepcopy(config), provider='es'), lookup_es)
    return result, config_of(result)


def test_m2_a_conditional_key_stays_in_the_block_of_a_mode_the_config_does_not_select():
    # The reviewer's config: the cloud mode selected, the self-managed block kept for a switch back
    config = {'profile': 'cloud-hosted', 'self-managed': {'host': 'es.internal', 'port': 9200}}
    result, converted = _es(config)

    assert result.errors == [] and result.warnings == [] and not result.touched
    assert converted == config


def test_a_conditional_key_stays_in_an_unselected_block_another_settings_text_happens_to_name():
    """
    The blocks a conditional drop reaches come from the selectors, never from any root text.

    A root ``label`` whose text is ``self-managed`` names that block for active_blocks (a refuse rule's reading),
    but the profile selects cloud-hosted: the self-managed host and port are that mode's, kept for a switch back.
    """
    schema = copy.deepcopy(ES_SCHEMA)
    schema['properties'].append({'name': 'label', 'path': 'label', 'type': 'string'})
    config = {'profile': 'cloud-hosted', 'label': 'self-managed', 'self-managed': {'host': 'es.internal', 'port': 9200}}

    def lookup(provider):
        return (schema, {'title': 'ES', 'legacy': ES_LEGACY}) if provider == 'es' else (None, None)

    result = convert_pipeline(pipe(copy.deepcopy(config), provider='es'), lookup)

    assert result.errors == [] and result.warnings == [] and not result.touched
    assert config_of(result) == config


def test_a_refuse_rule_reads_a_key_dropped_on_its_condition_as_evidence_of_a_pipe_saved_before():
    """
    The conditional drops are settled before the refusal: a stored token the when drops shows a pre-conversion save.

    A refuse rule's ``absent`` (the old default endpoint, never written) then counts for a pipe that stores no
    endpoint; before, the refusal ran first, saw no dropped key, and the pipe converted on the refused default.
    """
    refuse = [{'key': 'serverbase', 'in': ['https://ghe.old.example'], 'absent': 'https://ghe.old.example'}]
    refuse[0]['message'] = 'this pipe ran on the retired GitHub Enterprise host'
    result, _ = _github({'pat': {'token': 'ghp_x'}}, refuse=refuse)
    assert [entry['message'] for entry in result.errors] == ['this pipe ran on the retired GitHub Enterprise host']
    # The same token held only ENCRYPTED (a listed pat.token) is the same sign of an earlier save
    sealed = {'secureParameters': {'secure': ['pat.token'], 'token': 'ZW5j'}}
    result, _ = _github(sealed, refuse=refuse)
    assert [entry['message'] for entry in result.errors] == ['this pipe ran on the retired GitHub Enterprise host']
    # No token, so no sign of an earlier save: the existing no-evidence path, no refusal
    result, _ = _github({}, refuse=refuse)
    assert result.errors == []
    # The rule's own key held encrypted was stored, its value sealed: never read as absent, so the default
    # does not stand in for it and nothing is refused (batch 5: db_firestore's and tool_gcs's sealed authType)
    sealed_key = {'secureParameters': {'secure': ['pat.token', 'serverbase'], 'token': 'ZW5j'}}
    result, _ = _github(sealed_key, refuse=refuse)
    assert result.errors == []


def test_a_current_config_never_reads_the_legacy_default_profile_as_a_block_to_drop_from():
    """
    A current chunker on strategy token keeps its sentence block's chunk_size, though sentence is the legacy default.

    The legacy default profile is an OLD config's selection; in a current config a block of that name is the
    branch kept for a switch back, and a conditional drop (chunk_size when strategy is token) never reaches it.
    """
    schema = {
        'capabilities': 0,
        'params': [],
        'properties': [
            {
                'name': 'strategy',
                'path': 'strategy',
                'type': 'string',
                'default': 'token',
                'enum': {
                    'token': {'properties': [{'name': 'size', 'path': 'token.size', 'type': 'number'}]},
                    'sentence': {
                        'properties': [{'name': 'chunk_size', 'path': 'sentence.chunk_size', 'type': 'number'}]
                    },
                },
            }
        ],
    }
    legacy = {
        'selector': 'profile',
        'default': 'sentence',
        'profiles': {'sentence': {}, 'token': {}},
        'dropped': [{'key': 'chunk_size', 'when': {'strategy': ['token']}}],
    }
    config = {'strategy': 'token', 'sentence': {'chunk_size': 10}}
    result = convert_pipeline(
        pipe(copy.deepcopy(config), provider='fixture_chunker'),
        lambda p: (schema, {'title': 'Chunker', 'legacy': legacy}) if p == 'fixture_chunker' else (None, None),
    )

    assert result.errors == [] and result.warnings == [] and not result.touched
    assert config_of(result) == config


def test_a_key_two_conditional_entries_name_goes_where_either_holds():
    """Two entries for one key: each is kept and the key is dropped where ANY of their whens holds."""
    dropped = [
        {'key': 'token', 'when': {'credentialMap': [None]}},
        {'key': 'token', 'when': {'authType': ['app']}},
    ]
    # A PAT pipe with no map: the first entry holds (before, the second replaced it, and the token stayed)
    result, converted = _github({'pat': {'token': 'ghp_x'}}, dropped=dropped)
    assert result.errors == []
    assert 'ghp_x' not in json.dumps(converted)
    # With a map neither holds: the token is the map's fallback, kept
    _, kept = _github({'pat': {'token': 'ghp_x'}, 'credentialMap': MAP}, dropped=dropped)
    assert kept['pat'] == {'token': 'ghp_x'}


def test_m2_a_conditional_key_goes_at_the_root_and_from_the_selected_block():
    result, converted = _es({'profile': 'cloud-hosted', 'cloud-hosted': {'index': 'docs'}, 'host': 'h'})

    assert result.errors == []
    assert converted == {'profile': 'cloud-hosted', 'cloud-hosted': {'index': 'docs'}}


def test_l1_a_when_on_the_legacy_selector_reads_the_profile_an_old_pipe_selects():
    # The old pipe selects the cloud profile; its renamed store_mode keeps it out of the "current less dropped"
    # path. Its apikey is dropped on the profile the pipe selects, not on the schema default (self-managed)
    legacy = {'dropped': [{'key': 'apikey', 'when': {'profile': ['cloud-hosted']}}]}
    result, converted = _es({'profile': 'cloud-hosted', 'apikey': 'K', 'store_mode': True}, **legacy)

    assert result.errors == []
    assert converted == {'profile': 'cloud-hosted', 'storeMode': True}
    # On the self-managed profile the when is false: the key is that mode's setting, kept
    _, kept = _es({'profile': 'self-managed', 'apikey': 'K', 'store_mode': True}, **legacy)
    assert kept == {'self-managed': {'apikey': 'K'}, 'storeMode': True}


# ==== H1: a conditional key the pipe holds encrypted (secureParameters) =================================


def _decrypted(config):
    """The config as the engine's decrypt hands it to the node: every path the secure list names restored."""
    out = copy.deepcopy(config)
    block = out.pop('secureParameters', None) or {}
    for path in block.get('secure') or []:
        task_convert._set_path(out, path, f'<decrypted {path}>')
    return out


def test_a_conditional_drop_of_an_encrypted_token_removes_the_whole_block_when_no_secret_remains():
    saved = {'secureParameters': {'secure': ['pat.token'], 'token': 'ZW5j'}}
    result, converted = _github(saved)

    assert result.errors == []
    assert converted == {}
    assert _messages(result.warnings) == [
        'removed pat.token, which tool_github no longer takes in this configuration; '
        'the rest of its config is kept as written',
        'tool_github no longer holds pat.token: make a tool_github connection with that key and choose it for this '
        'node (Settings > Agent Connections), and rotate the key if this pipe was shared',
    ]
    # Validates and starts: it resolves, and the decrypt restores nothing into it
    assert resolveConfig(GITHUB_SCHEMA, _decrypted(converted)).to_dict()['credentialMap'] == []


def test_a_pat_pipe_saved_with_an_empty_map_loses_its_encrypted_token_as_one_with_no_map_does():
    """
    The engine leaves an empty map in the tree, unlisted: the map is empty here as in the node, so the token goes.

    Listed (as an older engine saved it), the empty map read as one with rows and the token stayed,
    while the node read it empty and asked for a connection the server never chose.
    """
    saved = {'pat': {}, 'credentialMap': [], 'secureParameters': {'secure': ['pat.token'], 'token': 'ZW5j'}}
    result, converted = _github(saved)

    assert result.errors == []
    assert converted == {'pat': {}, 'credentialMap': []}
    assert _messages(result.warnings) == [
        'removed pat.token, which tool_github no longer takes in this configuration; '
        'the rest of its config is kept as written',
        'tool_github no longer holds pat.token: make a tool_github connection with that key and choose it for this '
        'node (Settings > Agent Connections), and rotate the key if this pipe was shared',
    ]


def test_a_conditional_drop_of_an_encrypted_token_keeps_the_block_another_secret_needs():
    saved = {'authType': 'pat', 'secureParameters': {'secure': ['pat.token', 'app.privateKey'], 'token': 'ZW5j'}}
    result, converted = _github(saved)

    assert result.errors == []
    assert converted == {'authType': 'pat', 'secureParameters': {'secure': ['app.privateKey'], 'token': 'ZW5j'}}
    assert _messages(result.warnings)[-1] == (
        'tool_github no longer holds pat.token: make a tool_github connection with that key and choose it for this '
        'node (Settings > Agent Connections), and rotate the key if this pipe was shared. The old value stays, '
        'encrypted and unused, in the stored pipe until the pipe is saved again'
    )
    # The decrypt restores the private key alone: the token is never decrypted into the node again
    restored = _decrypted(converted)
    assert restored == {'authType': 'pat', 'app': {'privateKey': '<decrypted app.privateKey>'}}
    resolveConfig(GITHUB_SCHEMA, restored)


def test_an_encrypted_map_keeps_the_token_as_a_plaintext_map_does():
    """
    A map the engine encrypted holds rows: the token's when is false, and nothing is stripped.

    The engine lists a secret only when it holds a value (an empty one stays in
    the tree, unlisted: PipelineConfig::encryptSection), so a listed map is a
    map with rows, as a plaintext one is. A pipe an OLDER engine saved with an
    empty map listed cannot be told from this here (the server never
    decrypts): its token is kept, and the node's start says the map is saved
    empty and to choose a connection or save the pipe again, which unlists it.
    """
    saved = {'secureParameters': {'secure': ['pat.token', 'credentialMap'], 'token': 'ZW5j'}}
    result, converted = _github(saved)

    assert result.errors == [] and not result.touched and converted == saved
    # An old pipe whose profile block's map is encrypted reads it as set too
    old = {
        'profile': 'default',
        'default': {'token': 'ghp_x'},
        'secureParameters': {'secure': ['default.credentialMap']},
    }
    result, kept = _github(old)
    assert kept['pat'] == {'token': 'ghp_x'}
    # Its encrypted map cannot be moved to the root credentialMap (the engine seals each value under its
    # path): the notice names the setting to enter again, and never calls it a key the node no longer takes
    messages = _messages(result.warnings)
    assert 'default.credentialMap could not be carried over: enter credentialMap again' in messages
    assert not any('no longer takes' in message and 'credentialMap' in message for message in messages)
