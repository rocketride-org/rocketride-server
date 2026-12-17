# =============================================================================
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
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
# FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER
# DEALINGS IN THE SOFTWARE.
# =============================================================================

"""
The derived pipeline builder (plan package 6b).

Derived is the whole claim: every component, setting, lane and slot it takes
is one the WORKSPACE'S CATALOG declares, so it cannot offer a node the server
does not run or a setting a node does not have. These tests therefore build a
workspace catalog of their own and check both halves: what it accepts, and
what it refuses with what sentence.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rocketride.builder import BuilderError, Catalog, PipelineBuilder

# ==== A workspace =============================================================

#: A catalog of four components: a source, an agent with three slots, an LLM
#: and a response, as `sync_service_catalog` writes the index.
INDEX = [
    {
        'name': 'agent_source',
        'classType': ['source'],
        'description': 'The entry point of an agent.',
        'lanes': {'_source': ['questions', 'text']},
        'sourceKind': 'dispatched',
        'invoke': {'onComplete': {'min': 0, 'max': 1}, 'onError': {'min': 0, 'max': 1}},
    },
    {
        'name': 'agent_rocketride',
        'classType': ['agent', 'tool'],
        'description': 'The agent.',
        'lanes': {'questions': ['answers']},
        'invoke': {'llm': {'min': 1, 'max': 1}, 'memory': {'min': 1, 'max': 1}, 'tool': {'min': 0}},
    },
    {'name': 'llm_anthropic', 'classType': ['llm'], 'description': 'Claude.', 'lanes': {}},
    {'name': 'response_answers', 'classType': ['target'], 'description': 'Return answers.', 'lanes': {'answers': []}},
    {'name': 'tool_gmail', 'classType': ['tool'], 'description': 'Gmail.', 'lanes': {}},
    {'name': 'llm_openai', 'classType': ['llm'], 'description': 'GPT.', 'lanes': {'questions': ['answers']}},
    # A forward node: it reads any lane and produces what it read
    {'name': 'custom_forward', 'classType': ['transform'], 'description': 'Forward.', 'lanes': {'*': ['*']}},
    {'name': 'fetch_http', 'classType': ['transform'], 'description': 'HTTP.', 'lanes': {}},
    # A provider whose name a JavaScript object inherits (the TypeScript twin's hazard)
    {'name': 'constructor', 'classType': ['transform'], 'description': 'Named like a prototype member.', 'lanes': {}},
]

#: The per-component schemas, as the full definitions carry them (package 6a).
SCHEMAS = {
    'agent_rocketride': {
        'properties': [
            {'name': 'max_waves', 'path': 'max_waves', 'type': 'integer', 'default': 6},
            {'name': 'instructions', 'path': 'instructions', 'type': 'array'},
        ],
        'params': [{'field': 'max_waves', 'type': 'integer', 'default': 6}],
    },
    'llm_anthropic': {
        'properties': [{'name': 'model', 'path': 'model', 'type': 'string', 'default': 'claude-opus-5-5'}],
        'params': [{'field': 'model', 'type': 'string'}],
    },
    'tool_gmail': {
        'properties': [
            {'name': 'access', 'path': 'access', 'type': 'string', 'default': 'modify'},
            {'name': 'defaultTo', 'path': 'google.defaultTo', 'type': 'string', 'default': ''},
        ],
        'params': [{'field': 'access'}, {'field': 'google.defaultTo'}],
    },
    # Vendored by an OLDER provision: display fields only, no settings at all
    'agent_source': {'title': 'Agent', 'classType': ['source']},
    'response_answers': {'properties': [], 'params': []},
    # A selector, as the engine resolves llm_openai's `model`: each branch's
    # leaves are stored in a block named by the branch, beside the selector
    'llm_openai': {
        'properties': [
            {
                'name': 'model',
                'path': 'model',
                'type': 'string',
                'default': 'gpt-5.2',
                'enum': {
                    'custom': {
                        'title': 'Custom model',
                        'properties': [
                            {'name': 'customModel', 'path': 'custom.customModel', 'type': 'string'},
                            {'name': 'modelTotalTokens', 'path': 'custom.modelTotalTokens', 'type': 'number'},
                        ],
                    },
                    'gpt-5.2': {
                        'title': 'GPT-5.2',
                        'properties': [
                            {'name': 'modelTotalTokens', 'path': 'gpt-5.2.modelTotalTokens', 'type': 'constant'},
                        ],
                    },
                },
            },
            {'name': 'temperature', 'path': 'temperature', 'type': 'number', 'default': 0},
        ],
        'params': [
            {'field': 'model'},
            {'field': 'custom.customModel'},
            {'field': 'custom.modelTotalTokens'},
            {'field': 'temperature'},
        ],
    },
    'custom_forward': {'properties': [], 'params': []},
    # A root leaf and a grouped leaf share a short name, and two grouped
    # leaves share another
    'fetch_http': {
        'properties': [],
        'params': [
            {'field': 'local.timeout'},
            {'field': 'timeout'},
            {'field': 'local.retries'},
            {'field': 'remote.retries'},
        ],
    },
    'constructor': {'properties': [{'name': 'note', 'path': 'note', 'type': 'string'}], 'params': []},
}


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """A workspace with a vendored catalog: the index and one schema per component."""
    root = tmp_path / '.rocketride'
    (root / 'schema').mkdir(parents=True)
    (root / 'services-catalog.json').write_text(json.dumps(INDEX), encoding='utf-8')
    for name, schema in SCHEMAS.items():
        (root / 'schema' / f'{name}.json').write_text(json.dumps(schema), encoding='utf-8')
    return tmp_path


def _builder(workspace: Path, **kwargs) -> PipelineBuilder:
    """A builder over that workspace."""
    return PipelineBuilder(kwargs.pop('project_id', 'brief'), workspace=str(workspace), **kwargs)


# ==== What it builds ==========================================================


def test_a_built_pipeline_is_the_file_format_the_server_reads(workspace):
    """The output is a plain dict for use()/submit, in the .pipe field order."""
    build = _builder(workspace, name='Research brief', description='Researches a topic.')
    source = build.add('agent_source')
    agent = build.add('agent_rocketride', max_waves=8).reads('questions', source)
    build.add('llm_anthropic', model='claude-opus-5-5').serves('llm', agent)
    build.add('response_answers').reads('answers', agent)

    pipeline = build.build()

    assert pipeline['schema'] == 2 and pipeline['version'] == 1
    assert pipeline['project_id'] == 'brief'
    assert pipeline['name'] == 'Research brief'
    # The one source is found without naming it
    assert pipeline['source'] == 'agent_source_1'
    assert [c['id'] for c in pipeline['components']] == [
        'agent_source_1',
        'agent_rocketride_1',
        'llm_anthropic_1',
        'response_answers_1',
    ]
    # The wiring is the file's own: the reader declares its input, and the
    # SERVED component declares the control link
    assert pipeline['components'][1]['input'] == [{'lane': 'questions', 'from': 'agent_source_1'}]
    assert pipeline['components'][2]['control'] == [{'classType': 'llm', 'from': 'agent_rocketride_1'}]
    assert pipeline['components'][1]['config'] == {'max_waves': 8}
    # Nothing empty rides along: a component with no links carries none
    assert 'input' not in pipeline['components'][0] and 'control' not in pipeline['components'][0]


def test_ids_are_numbered_per_provider_unless_the_caller_names_them(workspace):
    build = _builder(workspace)
    first = build.add('llm_anthropic')
    second = build.add('llm_anthropic')
    named = build.add('tool_gmail', id='mail')

    assert (first.id, second.id, named.id) == ('llm_anthropic_1', 'llm_anthropic_2', 'mail')
    with pytest.raises(BuilderError, match='already has a component'):
        build.add('tool_gmail', id='mail')


def test_a_parameter_is_exposed_by_public_name_and_may_be_required(workspace):
    """The map is the pipeline's only interior a caller sees, and `required` is the object form."""
    build = _builder(workspace)
    source = build.add('agent_source')
    agent = build.add('agent_rocketride').reads('questions', source)
    mail = build.add('tool_gmail').serves('onComplete', source)

    build.expose('maxWaves', agent, 'max_waves')
    # By the short key a .pipe stores, or by the leaf's own schema path
    build.expose('notifyEmail', mail, 'defaultTo', required=True)

    pipeline = build.build()
    assert pipeline['parameters'] == {
        'maxWaves': 'agent_rocketride_1.max_waves',
        'notifyEmail': {'target': 'tool_gmail_1.google.defaultTo', 'required': True},
    }


def test_to_json_is_the_text_of_a_pipe_file(workspace):
    build = _builder(workspace)
    build.add('agent_source')

    text = build.to_json()

    assert text.endswith('\n')
    assert json.loads(text)['project_id'] == 'brief'


def test_choices_name_what_the_workspace_offers(workspace):
    build = _builder(workspace)

    assert build.choices('source') == ['agent_source']
    assert build.choices('tool') == ['agent_rocketride', 'tool_gmail']
    assert len(build.choices()) == len(INDEX)


# ==== What it refuses =========================================================


def test_a_component_the_catalog_does_not_list_is_refused_with_the_nearest_names(workspace):
    """A typo must not reach the server as an unknown provider: the catalog is the authority here."""
    build = _builder(workspace)

    with pytest.raises(BuilderError) as refusal:
        build.add('agent_rocketrider')
    assert 'agent_rocketride' in str(refusal.value)
    assert 'has no component' in str(refusal.value)


def test_a_setting_the_component_does_not_declare_is_refused_with_what_it_takes(workspace):
    build = _builder(workspace)
    agent = build.add('agent_rocketride')

    with pytest.raises(BuilderError) as refusal:
        agent.set(maxWaves=8)
    assert "declares no setting 'maxWaves'" in str(refusal.value)
    assert 'instructions, max_waves' in str(refusal.value)


def test_a_lane_the_producer_does_not_produce_is_refused_with_what_it_does(workspace):
    build = _builder(workspace)
    source = build.add('agent_source')
    agent = build.add('agent_rocketride')

    with pytest.raises(BuilderError) as refusal:
        agent.reads('documents', source)
    assert "does not produce 'documents'" in str(refusal.value)
    assert 'questions, text' in str(refusal.value)


def test_a_slot_the_controller_does_not_offer_is_refused_with_what_it_offers(workspace):
    build = _builder(workspace)
    agent = build.add('agent_rocketride')
    llm = build.add('llm_anthropic')

    with pytest.raises(BuilderError) as refusal:
        llm.serves('brain', agent)
    assert "offers no slot 'brain'" in str(refusal.value)
    assert 'llm, memory, tool' in str(refusal.value)


def test_a_leaf_that_is_not_a_per_call_parameter_cannot_be_exposed(workspace):
    build = _builder(workspace)
    agent = build.add('agent_rocketride')

    with pytest.raises(BuilderError) as refusal:
        build.expose('instructions', agent, 'instructions')
    assert 'is not a per-call parameter' in str(refusal.value)
    assert 'max_waves' in str(refusal.value)


def test_a_public_name_is_identifier_like_and_exposed_once(workspace):
    build = _builder(workspace)
    agent = build.add('agent_rocketride')

    with pytest.raises(BuilderError, match=r'\[A-Za-z0-9_\]\+'):
        build.expose('max-waves', agent, 'max_waves')
    build.expose('maxWaves', agent, 'max_waves')
    with pytest.raises(BuilderError, match='already exposed'):
        build.expose('maxWaves', agent, 'max_waves')


def test_a_workspace_whose_schema_carries_no_settings_says_so_rather_than_allowing_anything(workspace):
    """A builder whose promise is "the catalog decides" must not pretend when the catalog is silent."""
    build = _builder(workspace)
    source = build.add('agent_source')

    with pytest.raises(BuilderError) as refusal:
        source.set(prompt='hello')
    assert 'carries no settings' in str(refusal.value)
    assert 'rocketride login' in str(refusal.value)


def test_only_a_source_starts_a_run_and_several_must_be_chosen_between(workspace):
    build = _builder(workspace)
    source = build.add('agent_source')
    agent = build.add('agent_rocketride').reads('questions', source)

    with pytest.raises(BuilderError, match='is not a source'):
        build.start_at(agent)

    build.add('agent_source', id='second')
    with pytest.raises(BuilderError, match='more than one source'):
        build.build()
    assert build.start_at(source).build()['source'] == 'agent_source_1'


def test_an_empty_pipeline_and_a_malformed_id_are_refused(workspace):
    with pytest.raises(BuilderError, match='one dot-free segment'):
        _builder(workspace, project_id='acme.brief')
    with pytest.raises(BuilderError, match='no components'):
        _builder(workspace).build()


def test_a_workspace_with_no_vendored_catalog_says_how_to_get_one(tmp_path):
    with pytest.raises(BuilderError) as refusal:
        Catalog(str(tmp_path))
    assert 'services-catalog.json' in str(refusal.value)
    assert 'rocketride login' in str(refusal.value)


# ==== Review fixes ============================================================


#: Provider name -> the schema file name the catalog sync writes for it. The
#: TypeScript suite holds the same table, so the two builders read the same files.
ENCODED_SCHEMA_NAMES = {
    'custom%node': 'custom%25node',
    'café': 'caf%C3%A9',
    '..dots': '%2E%2Edots',
    'plain_node': 'plain_node',
}


def test_a_schema_is_read_under_the_name_the_catalog_sync_writes(tmp_path):
    """A provider name the sync percent-encodes must be found under that encoding, not as written."""
    from rocketride_common.provision import _sanitize_service_name

    root = tmp_path / '.rocketride'
    (root / 'schema').mkdir(parents=True)
    index = [{'name': name, 'classType': ['tool'], 'lanes': {}} for name in ENCODED_SCHEMA_NAMES]
    (root / 'services-catalog.json').write_text(json.dumps(index), encoding='utf-8')
    definitions = {}
    for name, file_name in ENCODED_SCHEMA_NAMES.items():
        # The table is the sync's own encoding
        assert _sanitize_service_name(name) == file_name
        definitions[name] = {'properties': [{'name': 'note', 'path': 'note'}], 'params': [], 'title': name}
        (root / 'schema' / f'{file_name}.json').write_text(json.dumps(definitions[name]), encoding='utf-8')
    catalog = Catalog(str(tmp_path))

    for name, definition in definitions.items():
        assert catalog.schema(name) == definition, name
    assert PipelineBuilder('brief', catalog=catalog).add('custom%node', note='hi').config == {'note': 'hi'}


def test_a_selector_branch_block_is_configuration_stored_nested(workspace):
    """`custom` is llm_openai's custom-model block: declared by the selector, stored as a .pipe stores it."""
    build = _builder(workspace)

    llm = build.add('llm_openai', model='custom', custom={'customModel': 'my-model'}, temperature=0.5)

    assert llm.as_dict()['config'] == {'model': 'custom', 'custom': {'customModel': 'my-model'}, 'temperature': 0.5}


def test_a_branch_block_takes_only_what_its_branch_declares(workspace):
    llm = _builder(workspace).add('llm_openai')

    with pytest.raises(BuilderError) as refusal:
        llm.set(custom={'customModell': 'my-model'})
    assert "declares no setting 'custom.customModell'" in str(refusal.value)
    assert 'customModel, modelTotalTokens' in str(refusal.value)
    with pytest.raises(BuilderError, match="'custom' is a block of settings"):
        llm.set(custom='my-model')
    # A name no leaf and no branch declares is still refused, naming both
    with pytest.raises(BuilderError) as refusal:
        llm.set(customs={})
    assert "declares no setting 'customs'" in str(refusal.value)
    assert 'model, temperature' in str(refusal.value) and 'custom' in str(refusal.value)
    assert llm.config == {}


def test_a_producer_declaring_any_lane_produces_every_lane(workspace):
    """`*` is the engine's wildcard: a forward node produces whatever it is asked to."""
    build = _builder(workspace)
    forward = build.add('custom_forward')

    reader = build.add('response_answers').reads('text', forward)

    assert reader.input == [{'lane': 'text', 'from': 'custom_forward_1'}]


def test_a_failed_add_leaves_the_builder_as_it_was(workspace):
    """A refused setting must not leave the component behind, nor spend its id."""
    build = _builder(workspace)

    with pytest.raises(BuilderError, match="declares no setting 'maxWaves'"):
        build.add('agent_rocketride', id='agent', maxWaves=8)
    with pytest.raises(BuilderError, match="declares no setting 'maxWaves'"):
        build.add('agent_rocketride', maxWaves=8)

    assert build.add('agent_rocketride', id='agent', max_waves=8).id == 'agent'
    assert build.add('agent_rocketride').id == 'agent_rocketride_1'
    assert [c['id'] for c in build.build()['components']] == ['agent', 'agent_rocketride_1']


def test_a_component_of_another_builder_is_refused(workspace):
    """A handle from another pipeline would name a component this pipeline does not contain."""
    other = _builder(workspace)
    foreign_source = other.add('agent_source', id='foreign')
    foreign_agent = other.add('agent_rocketride')
    build = _builder(workspace)
    agent = build.add('agent_rocketride')
    llm = build.add('llm_anthropic')

    with pytest.raises(BuilderError, match="'foreign' was not added to this pipeline"):
        build.start_at(foreign_source)
    with pytest.raises(BuilderError, match="'foreign' was not added to this pipeline"):
        agent.reads('questions', foreign_source)
    with pytest.raises(BuilderError, match="'agent_rocketride_1' was not added to this pipeline"):
        llm.serves('llm', foreign_agent)
    with pytest.raises(BuilderError, match="'agent_rocketride_1' was not added to this pipeline"):
        build.expose('maxWaves', foreign_agent, 'max_waves')
    assert agent.input == [] and llm.control == [] and 'maxWaves' not in build.parameters
    # The builder's own handles still work
    build.expose('maxWaves', agent, 'max_waves')
    llm.serves('llm', agent)


def test_a_public_name_is_ascii_as_the_server_requires(workspace):
    build = _builder(workspace)
    agent = build.add('agent_rocketride')

    with pytest.raises(BuilderError, match=r'\[A-Za-z0-9_\]\+'):
        build.expose('café', agent, 'max_waves')
    build.expose('cafe', agent, 'max_waves')


def test_an_exact_parameter_path_wins_over_a_short_name(workspace):
    build = _builder(workspace)
    http = build.add('fetch_http')

    build.expose('limit', http, 'timeout')
    build.expose('localLimit', http, 'local.timeout')

    assert build.parameters == {'limit': 'fetch_http_1.timeout', 'localLimit': 'fetch_http_1.local.timeout'}


def test_an_ambiguous_short_name_is_refused_naming_the_paths(workspace):
    """The builder never picks one of two leaves: the caller names it."""
    build = _builder(workspace)
    http = build.add('fetch_http')

    with pytest.raises(BuilderError) as refusal:
        build.expose('retries', http, 'retries')
    assert str(refusal.value) == 'retries is ambiguous: name one of local.retries, remote.retries'
    assert build.parameters == {}
    build.expose('retries', http, 'remote.retries')


def test_the_names_a_javascript_object_inherits_are_ordinary_names(workspace):
    """Parity with the TypeScript builder's prototype-free maps; a dict answers only for its own keys."""
    build = _builder(workspace)

    with pytest.raises(BuilderError, match="has no component 'toString'"):
        build.add('toString')
    assert build.catalog.schema('toString') == {}
    assert build.add('constructor', note='x').config == {'note': 'x'}
    agent = build.add('agent_rocketride')
    with pytest.raises(BuilderError, match="declares no setting 'toString'"):
        agent.set(toString='x')
    build.expose('constructor', agent, 'max_waves')
    with pytest.raises(BuilderError, match='already exposed'):
        build.expose('constructor', agent, 'max_waves')
    assert build.parameters == {'constructor': 'agent_rocketride_1.max_waves'}
