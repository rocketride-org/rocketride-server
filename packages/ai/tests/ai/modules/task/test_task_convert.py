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

import pytest
import rocketlib
from rocketlib import resolveConfig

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
    ):
        result, _ = _provider({'model': 'm', 'base_url': stored}, **rules)
        messages = [w['message'] for w in result.warnings]
        assert f'this pipe used the server {named}' in messages, stored
        assert not any(secret in message for message in messages for secret in ('secret', 'sk-123', 'token@', 'part'))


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
REFUSE_RULE_MEMBERS = {'key', 'message', 'in', 'notIn'}


def _strip_jsonc():
    """The node lint's own JSONC reader (services files carry // comments and trailing commas)."""
    spec = importlib.util.spec_from_file_location('_lint_node_code_for_refuse', REPO / 'scripts' / 'lint-node-code.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.strip_jsonc


#: The members a warn rule may have.
WARN_RULE_MEMBERS = {'key', 'message'}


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
        if not isinstance(rule.get('message'), str) or '{value}' not in rule['message']:
            problems.append(f'{at}: no message naming {{value}}')
    return problems


def _refuse_rule_problems(root: Path) -> list:
    """
    Every malformed ``legacy.refuse`` or ``legacy.warn`` rule in the services files under ``root``'s nodes, by file and index.

    Args:
        root: A repository root (``nodes/src/nodes/*/services*.json`` under it).

    Returns:
        The problems, one line each; empty when every rule is well formed.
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
            modes = [mode for mode in ('in', 'notIn') if mode in rule]
            if len(modes) != 1:
                problems.append(f'{at}: needs exactly one of in / notIn, has {modes}')
                continue
            values = rule[modes[0]]
            if not isinstance(values, list) or not values or not all(isinstance(v, str) and v.strip() for v in values):
                problems.append(f'{at}: {modes[0]} is not a non-empty list of strings')
    return problems


def test_every_shipped_refuse_rule_is_well_formed():
    """
    The converter skips a malformed rule at run time, so a typo would fail OPEN: a pipe on a
    self-hosted server would convert onto the provider. CI catches it here instead: every rule a
    shipped services file carries has a string key, a non-empty message, and exactly one of
    `in` / `notIn` as a non-empty list of strings.
    """
    problems = _refuse_rule_problems(REPO)
    assert not problems, '\n'.join(problems)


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
                    ],
                    'warn': [
                        'not an object',
                        {'key': 'region', 'message': 'names no value'},
                        {'message': 'used {value}'},
                        {'key': 'region', 'message': 'used {value}', 'in': ['cn']},
                    ],
                }
            }
        ),
        encoding='utf-8',
    )
    report = '\n'.join(_refuse_rule_problems(tmp_path))
    for expected in (
        'legacy.refuse[0]: not an object',
        'legacy.refuse[1]: needs exactly one of in / notIn',
        'legacy.refuse[2]: needs exactly one of in / notIn',
        'legacy.refuse[3]: no message',
        'legacy.refuse[4]: no string key',
        'legacy.refuse[5]: notIn is not a non-empty list of strings',
        "legacy.refuse[6]: unknown members ['notin']",
        'legacy.warn[0]: not an object',
        'legacy.warn[1]: no message naming {value}',
        'legacy.warn[2]: no string key',
        "legacy.warn[3]: unknown members ['in']",
    ):
        assert expected in report, expected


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
        {'name': 'parameters', 'properties': [{'name': 'account', 'path': 'parameters.account', 'type': 'string'}]},
        {'name': 'containers', 'path': 'containers', 'type': 'array', 'item': {'name': 'container', 'type': 'string'}},
        {'name': 'include', 'path': 'include', 'type': 'array', 'item': {'name': 'path', 'type': 'string'}},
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


@pytest.mark.parametrize('path', ['*/docs', 'data-*/x', 'c?/x', '[ab]/x', '${ROCKETRIDE_CONTAINER}/x'])
def test_a_first_segment_that_is_no_single_name_is_refused(path):
    # A wildcard or a placeholder is no container a connection could allow, listed or not
    for config in ({'include': ['alpha/x', path]}, {'containers': ['alpha'], 'include': [path]}):
        result, kept = _store(config)
        assert len(result.errors) == 1 and 'names no single one of its containers' in result.errors[0]['message']
        assert kept == config and not result.touched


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
    # A path is no secret, but what a warning echoes goes through the legacy.warn redaction
    result, kept = _store({'include': ['user:secret@host/x']})
    assert kept['containers'] == ['user:secret@host']
    assert not any('secret' in w['message'] for w in result.warnings)


def test_a_malformed_scope_rule_is_skipped():
    config = {'include': ['alpha/x']}
    for rule in (
        7,
        ['containers'],
        {'field': 'containers', 'from': 'include'},
        {'field': 'containers', 'from': 'include', 'message': 'names nothing'},
        {'field': 'nope', 'from': 'include', 'message': DERIVED},
        {'field': 'containers', 'from': '', 'message': DERIVED},
    ):
        result, kept = _store(config, scopeFromPaths=rule)
        assert not result.errors and not result.touched and kept == config, rule
