"""
Unit tests for ai.modules.task.pipeline.

``resolve_implied_source`` is a pure helper used when a pipeline submission
omits an explicit ``source`` field. It scans every component, returns the id
of the single ``config.mode == 'Source'`` component, and refuses to guess
when the pipeline contains more than one.

No helper here fills a ``${...}``: it is text, passed on as written (``test_placeholders_as_text.py``).
"""

import json

import pytest

import ai.modules.task.pipeline as pipeline_module
from ai.modules.task.pipeline import (
    FORMAT_MARKER_MISSING,
    FORMAT_MARKER_MISSING_VERSION,
    format_marker_problem,
    node_name_problem,
    resolve_implied_source,
)


# ---------------------------------------------------------------------------
# Empty / degenerate input
# ---------------------------------------------------------------------------


def test_empty_pipeline_returns_none():
    """A pipeline with no components returns None."""
    assert resolve_implied_source({}) is None


def test_pipeline_with_empty_components_returns_none():
    """``components`` present but empty also returns None."""
    assert resolve_implied_source({'schema': 2, 'components': []}) is None


def test_pipeline_with_no_source_mode_returns_none():
    """Components without any ``config.mode == 'Source'`` return None."""
    pipeline = {
        'schema': 2,
        'components': [
            {'id': 'a', 'config': {'mode': 'Filter'}},
            {'id': 'b', 'config': {'mode': 'Sink'}},
            {'id': 'c'},  # no config at all
        ],
    }
    assert resolve_implied_source(pipeline) is None


# ---------------------------------------------------------------------------
# Single source component (happy path)
# ---------------------------------------------------------------------------


def test_single_source_returns_its_id():
    """When exactly one component has mode='Source', its id is returned."""
    pipeline = {
        'schema': 2,
        'components': [
            {'id': 'reader', 'config': {'mode': 'Source'}},
            {'id': 'classifier', 'config': {'mode': 'Filter'}},
        ],
    }
    assert resolve_implied_source(pipeline) == 'reader'


def test_single_source_returns_none_if_id_missing():
    """If the source component has no ``id`` field, the function returns None."""
    pipeline = {'schema': 2, 'components': [{'config': {'mode': 'Source'}}]}
    assert resolve_implied_source(pipeline) is None


def test_source_position_in_list_does_not_matter():
    """The source can appear anywhere in the components list."""
    pipeline = {
        'schema': 2,
        'components': [
            {'id': 'a', 'config': {'mode': 'Filter'}},
            {'id': 'b', 'config': {'mode': 'Filter'}},
            {'id': 'src', 'config': {'mode': 'Source'}},  # last
            {'id': 'c', 'config': {'mode': 'Sink'}},
        ],
    }
    assert resolve_implied_source(pipeline) == 'src'


# ---------------------------------------------------------------------------
# Multiple sources (error path)
# ---------------------------------------------------------------------------


def test_multiple_sources_raises_value_error():
    """A pipeline with more than one source component is ambiguous and rejected."""
    pipeline = {
        'schema': 2,
        'components': [
            {'id': 'src1', 'config': {'mode': 'Source'}},
            {'id': 'src2', 'config': {'mode': 'Source'}},
        ],
    }
    with pytest.raises(ValueError, match='multiple source components'):
        resolve_implied_source(pipeline)


# ---------------------------------------------------------------------------
# Robustness against odd shapes
# ---------------------------------------------------------------------------


def test_component_without_config_is_ignored():
    """Missing ``config`` defaults to empty dict; component contributes nothing."""
    pipeline = {
        'schema': 2,
        'components': [
            {'id': 'no_config'},
            {'id': 'src', 'config': {'mode': 'Source'}},
        ],
    }
    assert resolve_implied_source(pipeline) == 'src'


def test_component_with_empty_mode_is_ignored():
    """Empty-string mode is treated as 'not a source'."""
    pipeline = {
        'schema': 2,
        'components': [
            {'id': 'blank', 'config': {'mode': ''}},
            {'id': 'src', 'config': {'mode': 'Source'}},
        ],
    }
    assert resolve_implied_source(pipeline) == 'src'


def test_a_null_config_reads_as_empty():
    """``"config": null`` passes the source search as an empty config instead of crashing it."""
    pipeline = {
        'schema': 2,
        'components': [{'id': 'blank', 'config': None}, {'id': 'src', 'config': {'mode': 'Source'}}],
    }
    assert resolve_implied_source(pipeline) == 'src'


@pytest.mark.parametrize(
    ('config', 'kind'), [('text', 'a string'), ([1], 'an array'), (3, 'a number'), (True, 'a boolean')]
)
def test_a_config_that_is_not_an_object_is_refused_naming_its_component(config, kind):
    """A config of another JSON kind is refused with a sentence naming the component and the kind, not its value."""
    pipeline = {'schema': 2, 'components': [{'id': 'reader', 'config': config}]}
    with pytest.raises(ValueError) as raised:
        resolve_implied_source(pipeline)
    assert str(raised.value) == f'Pipeline component "reader": its "config" must be an object, not {kind}'


@pytest.mark.parametrize(('component', 'kind'), [(None, 'null'), ('reader', 'a string'), ([], 'an array')])
def test_a_component_that_is_not_an_object_is_refused_naming_its_place(component, kind):
    """A component of another JSON kind is refused naming its place in the list (it has no id to name)."""
    pipeline = {'schema': 2, 'components': [{'id': 'src', 'config': {'mode': 'Source'}}, component]}
    with pytest.raises(ValueError) as raised:
        resolve_implied_source(pipeline)
    assert str(raised.value) == f'Pipeline component 2 must be an object, not {kind}'


def test_a_bad_config_without_an_id_is_named_by_its_place():
    pipeline = {'schema': 2, 'components': [{'config': 'text'}]}
    with pytest.raises(ValueError, match=r'^Pipeline component 1: its "config" must be an object, not a string$'):
        resolve_implied_source(pipeline)


@pytest.mark.parametrize('mode_value', ['source', 'SOURCE', 'src', 'Sink'])
def test_mode_match_is_case_sensitive_and_exact(mode_value):
    """Only the literal string 'Source' counts; case / abbreviations do not."""
    pipeline = {'schema': 2, 'components': [{'id': 'maybe', 'config': {'mode': mode_value}}]}
    assert resolve_implied_source(pipeline) is None


# ---------------------------------------------------------------------------
# No placeholder is filled
# ---------------------------------------------------------------------------


def test_no_helper_fills_a_placeholder_from_an_environment():
    """The fillers and the prefix that let a ``ROCKETRIDE_`` placeholder through are gone: a ``${...}`` stays text."""
    for name in ('resolve_pipeline_env', 'references_env', 'substituted_env', 'ALLOWED_ENV_PREFIX'):
        assert not hasattr(pipeline_module, name), name


# ---------------------------------------------------------------------------
# The format marker: the root schema, a number with an integer value of at least 2 (2 and 2.0 alike)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('text', ['2', '3', '10'])
def test_an_integer_marker_of_at_least_2_passes(text):
    """A later format raises the number, and every format from 2 on is read."""
    pipeline = json.loads('{"schema": ' + text + ', "components": []}')
    assert format_marker_problem(pipeline) is None


@pytest.mark.parametrize('text', ['2.0', '2e0', '2.0e0', '2.00', '20e-1', '0.2e1', '3.0'])
def test_a_marker_written_as_a_whole_real_passes(text):
    """2.0 is the JSON number 2: a .pipe parsed here keeps it a float, and a JavaScript reader of the same file sends 2."""
    pipeline = json.loads('{"schema": ' + text + ', "components": []}')
    assert type(pipeline['schema']) is float
    assert format_marker_problem(pipeline) is None


@pytest.mark.parametrize(
    'text',
    [
        pytest.param('true', id='a bool (True is an int in Python)'),
        pytest.param('false', id='false'),
        pytest.param('2.5', id='a real with a fraction'),
        pytest.param('1.9', id='a real below 2'),
        pytest.param('1.0', id='a whole real below 2'),
        pytest.param('1', id='an integer below 2'),
        pytest.param('0', id='zero'),
        pytest.param('-2', id='a negative integer'),
        pytest.param('NaN', id='not a number'),
        pytest.param('Infinity', id='an infinity'),
        pytest.param('-Infinity', id='a negative infinity'),
        pytest.param('1e400', id='an exponent that overflows to an infinity'),
        pytest.param('2' + '0' * 400, id='an integer too large for a double'),
        pytest.param('"2"', id='a string'),
        pytest.param('null', id='null'),
    ],
)
def test_a_marker_that_is_no_integer_of_at_least_2_is_refused(text):
    """The same set the engine refuses: a fraction, a number below 2, a non-finite number or no number at all."""
    pipeline = json.loads('{"schema": ' + text + ', "components": []}')
    assert format_marker_problem(pipeline) == FORMAT_MARKER_MISSING


def test_no_marker_is_refused_and_a_registry_version_says_to_publish_again():
    assert format_marker_problem({'components': []}) == FORMAT_MARKER_MISSING
    assert format_marker_problem({'components': []}, version=True) == FORMAT_MARKER_MISSING_VERSION
    assert format_marker_problem('not a pipeline') == FORMAT_MARKER_MISSING


def _named(provider, **component):
    return {'schema': 2, 'components': [{'id': 'hook_1', 'provider': provider, **component}]}


@pytest.mark.parametrize('provider', ['rocketride.webhook', 'acme.echo', 'RocketRide.Webhook'])
def test_a_node_named_in_full_passes(provider):
    assert node_name_problem(_named(provider)) is None
    assert format_marker_problem(_named(provider)) is None


def test_a_node_named_without_its_namespace_is_refused_with_the_name_to_write():
    said = node_name_problem(_named('webhook'))

    assert said == (
        'Pipeline component "hook_1" names its node "webhook" without its namespace: write the node\'s full '
        'name, "rocketride.webhook" for a node the platform ships'
    )
    # Every door asks the format refusal, so each of them refuses it in these words
    assert format_marker_problem(_named('webhook')) == said
    assert format_marker_problem(_named('webhook'), version=True) == f'{said}, and publish the pipeline again'


def test_a_component_without_an_id_is_named_by_its_place():
    pipeline = {'schema': 2, 'components': [{'id': 'a', 'provider': 'acme.echo'}, {'provider': 'webhook'}]}

    assert node_name_problem(pipeline).startswith('Pipeline component 2 names its node "webhook"')


def test_a_sources_type_is_the_nodes_full_name_too():
    # The engine loads a source by its config's type, so a bare one there names a node that does not exist
    bare = _named('rocketride.webhook', config={'mode': 'Source', 'type': 'webhook'})
    full = _named('rocketride.webhook', config={'mode': 'Source', 'type': 'rocketride.webhook'})
    absent = _named('rocketride.webhook', config={'mode': 'Source'})

    assert node_name_problem(bare) == (
        'Pipeline component "hook_1" is a source whose "type" is "webhook": write the node\'s full name there '
        'too, "rocketride.webhook"'
    )
    assert node_name_problem(full) is None and node_name_problem(absent) is None


@pytest.mark.parametrize('stated', ['webhook', 'rocketride.tools'])
def test_the_source_the_pipeline_names_is_checked_without_a_mode(stated):
    # The engine makes the named source a source and loads it by its type, mode or none (pipeline_config.cpp)
    pipeline = {**_named('rocketride.webhook', config={'type': stated}), 'source': 'hook_1'}

    assert node_name_problem(pipeline) == (
        f'Pipeline component "hook_1" is a source whose "type" is "{stated}": write the node\'s full name there '
        'too, "rocketride.webhook"'
    )


def test_a_source_mode_in_any_case_is_a_source():
    # The engine reads the mode without its case (validate_pipeline.cpp), so "source" marks one too
    pipeline = _named('rocketride.webhook', config={'mode': 'source', 'type': 'webhook'})

    assert node_name_problem(pipeline) == (
        'Pipeline component "hook_1" is a source whose "type" is "webhook": write the node\'s full name there '
        'too, "rocketride.webhook"'
    )


def test_a_type_of_a_node_that_is_no_source_is_the_nodes_own_setting():
    assert node_name_problem(_named('rocketride.search_exa', config={'type': 'keyword'})) is None
    # Nor when the pipeline names another component its source
    hook = {'id': 'hook_1', 'provider': 'rocketride.webhook'}
    search = {'id': 'search_1', 'provider': 'rocketride.search_exa', 'config': {'type': 'keyword'}}
    pipeline = {'schema': 2, 'source': 'hook_1', 'components': [hook, search]}
    assert node_name_problem(pipeline) is None


def _two_sources(hook_type):
    """The search node is the pipeline's own source; the webhook beside it carries the given type."""
    hook = {'id': 'hook_1', 'provider': 'rocketride.webhook', 'config': {'type': hook_type}}
    search = {'id': 'search_1', 'provider': 'rocketride.search_exa', 'config': {'type': 'keyword'}}
    return {'schema': 2, 'source': 'search_1', 'components': [hook, search]}


def test_the_source_the_request_names_overrides_the_pipelines_own():
    # A run of hook_1 never loads search_1 by its type, so its type is the search node's own setting
    pipeline = _two_sources('rocketride.webhook')

    assert node_name_problem(pipeline, 'hook_1') is None
    assert format_marker_problem(pipeline, source='hook_1') is None
    # Without the request's source, the pipeline's own is the one checked, as before
    assert node_name_problem(pipeline).startswith('Pipeline component "search_1" is a source whose "type" is "keyword"')


def test_the_source_the_request_names_is_checked():
    said = (
        'Pipeline component "hook_1" is a source whose "type" is "webhook": write the node\'s full name there '
        'too, "rocketride.webhook"'
    )

    assert node_name_problem(_two_sources('webhook'), 'hook_1') == said
    assert format_marker_problem(_two_sources('webhook'), version=True, source='hook_1') == (
        f'{said}, and publish the pipeline again'
    )


def test_a_source_mode_the_run_does_not_use_is_not_checked():
    # The engine opens only the named source by its type (task/pipe/Pipeline.cpp beginTask); another component
    # whose mode is Source is never loaded by it in this run, and its own run checks it when it starts
    other = {'id': 'chat_1', 'provider': 'rocketride.chat', 'config': {'mode': 'Source', 'type': 'chat'}}
    pipeline = {**_two_sources('rocketride.webhook'), 'source': 'hook_1'}
    pipeline['components'].append(other)

    assert node_name_problem(pipeline) is None
    assert node_name_problem(pipeline, 'chat_1').startswith('Pipeline component "chat_1" is a source')


@pytest.mark.parametrize(
    'component', ['text', None, {'id': 'a'}, {'id': 'a', 'provider': 7}, {'id': 'a', 'provider': ''}]
)
def test_what_the_component_checks_refuse_is_left_to_them(component):
    assert node_name_problem({'schema': 2, 'components': [component]}) is None


def test_a_canvas_note_names_no_node_and_gets_no_namespace_sentence():
    # The builder saves a note as a component whose provider is the note marker: it is no node's name
    note = {'id': 'annotation_1', 'provider': 'annotation', 'config': {'content': 'why this is wired so'}}
    pipeline = {'schema': 2, 'components': [{'id': 'hook_1', 'provider': 'rocketride.webhook'}, note]}

    assert node_name_problem(pipeline) is None
    # A node named bare beside it is still the one refused
    pipeline['components'].append({'id': 'llm_1', 'provider': 'llm_openai'})
    assert node_name_problem(pipeline).startswith('Pipeline component "llm_1" names its node "llm_openai"')


@pytest.mark.parametrize(
    'provider',
    [
        'rocketride.discord',
        'rocketride.telegram',
        'rocketride.filestore_source',
        'rocketride.scraper_beautifulsoup_source',
    ],
)
def test_resolve_implied_source_recognizes_modeless_python_source_nodes(provider):
    """Python source nodes that declare no top-level mode resolve as the implied source."""
    pipeline = {'schema': 2, 'components': [{'id': 'src_1', 'provider': provider, 'config': {'type': provider}}]}
    assert resolve_implied_source(pipeline) == 'src_1'


def test_resolve_implied_source_distinguishes_modeless_and_mode_declared_sources():
    """Two modeless sources raise MultipleSourcesError, while a mode-declaring source without mode still yields None."""
    two = {
        'schema': 2,
        'components': [
            {'id': 'disc_1', 'provider': 'rocketride.discord', 'config': {'type': 'rocketride.discord'}},
            {'id': 'tg_1', 'provider': 'rocketride.telegram', 'config': {'type': 'rocketride.telegram'}},
        ],
    }
    with pytest.raises(pipeline_module.MultipleSourcesError):
        resolve_implied_source(two)

    unmarked_webhook = {'schema': 2, 'components': [{'id': 'hook_1', 'provider': 'rocketride.webhook', 'config': {}}]}
    assert resolve_implied_source(unmarked_webhook) is None

    mixed = {
        'schema': 2,
        'components': [
            {'id': 'hook_1', 'provider': 'rocketride.webhook', 'config': {'mode': 'Source'}},
            {'id': 'disc_1', 'provider': 'rocketride.discord', 'config': {'type': 'rocketride.discord'}},
        ],
    }
    assert resolve_implied_source(mixed) == 'hook_1'

    two_marked_and_modeless = {
        'schema': 2,
        'components': [
            {'id': 'hook_1', 'provider': 'rocketride.webhook', 'config': {'mode': 'Source'}},
            {'id': 'hook_2', 'provider': 'rocketride.webhook', 'config': {'mode': 'Source'}},
            {'id': 'disc_1', 'provider': 'rocketride.discord', 'config': {'type': 'rocketride.discord'}},
        ],
    }
    with pytest.raises(pipeline_module.MultipleSourcesError):
        resolve_implied_source(two_marked_and_modeless)


def test_resolve_implied_source_and_node_name_problem_use_node_store_served():
    """Rail-served modeless source nodes resolve via node_store.served and enforce full type names."""
    from ai.modules.task import node_store

    served_node = {
        'entry': {},
        'definition': {'classType': ['source'], 'properties': ['type', {'name': 'parameters', 'properties': []}]},
    }
    pipeline = {
        'schema': 2,
        'components': [{'id': 'src_1', 'provider': 'acme.custom_source', 'config': {'type': 'custom_source'}}],
    }
    with node_store.using({'acme.custom_source': served_node}):
        assert resolve_implied_source(pipeline) == 'src_1'
        problem = node_name_problem(pipeline)
        assert problem is not None and 'acme.custom_source' in problem

    base_mode_node = {
        'entry': {},
        'definition': {'classType': ['source'], 'properties': ['type', {'base': 'acme.mode'}]},
    }
    mode_only_pipeline = {
        'schema': 2,
        'components': [{'id': 'flt_1', 'provider': 'acme.mode_node', 'config': {'mode': 'Filter'}}],
    }
    with node_store.using({'acme.mode_node': base_mode_node}):
        assert resolve_implied_source(mode_only_pipeline) is None


def test_declares_mode_uses_resolved_property_name_including_inherited_overrides():
    """A ``base`` ending in ``.mode`` does not suppress inference when the resolved property name is not ``mode``."""
    from ai.modules.task import node_store

    renamed_base_node = {
        'entry': {},
        'definition': {
            'classType': ['source'],
            'propertyDefinitions': {'acme.mode': {'name': 'flavor'}},
            'properties': ['type', {'base': 'acme.mode'}],
        },
    }
    chained_rename_node = {
        'entry': {},
        'definition': {
            'classType': ['source'],
            'propertyDefinitions': {
                'acme.mode': {'base': 'acme.inner'},
                'acme.inner': {'name': 'flavor'},
            },
            'properties': ['type', {'base': 'acme.mode'}],
        },
    }
    renamed_to_mode_node = {
        'entry': {},
        'definition': {
            'classType': ['source'],
            'propertyDefinitions': {'acme.flavor': {'name': 'mode'}},
            'properties': ['type', {'base': 'acme.flavor'}],
        },
    }
    schema_resolved_node = {
        'entry': {},
        'definition': {'classType': ['source'], 'properties': ['type', {'base': 'acme.mode'}]},
        'schema': {'properties': [{'name': 'type'}, {'name': 'flavor'}]},
    }

    with node_store.using(
        {
            'acme.renamed': renamed_base_node,
            'acme.chained': chained_rename_node,
            'acme.to_mode': renamed_to_mode_node,
            'acme.schema_resolved': schema_resolved_node,
        }
    ):
        assert resolve_implied_source({'schema': 2, 'components': [{'id': 's1', 'provider': 'acme.renamed'}]}) == 's1'
        assert resolve_implied_source({'schema': 2, 'components': [{'id': 's2', 'provider': 'acme.chained'}]}) == 's2'
        assert resolve_implied_source({'schema': 2, 'components': [{'id': 's3', 'provider': 'acme.to_mode'}]}) is None
        assert (
            resolve_implied_source({'schema': 2, 'components': [{'id': 's4', 'provider': 'acme.schema_resolved'}]})
            == 's4'
        )
