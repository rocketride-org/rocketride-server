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

"""What a start refuses in a pipeline's components, refused alike at validate and at publish (component_checks)."""

import sys
import types

import pytest
from rocketlib import IJson, validatePipeline

from ai.modules.task import component_checks
from ai.modules.task.component_checks import component_problems


def _engine_errors(component):
    """The engine's own validate errors for a pipeline of one webhook and ``component``."""
    pipeline = {
        'schema': 2,
        'source': 'webhook_1',
        'components': [
            {
                'id': 'webhook_1',
                'provider': 'rocketride.webhook',
                'config': {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'},
            },
            component,
        ],
    }
    data = IJson.toDict(validatePipeline({'pipeline': pipeline}, []))
    return [str(entry.get('message')) for entry in data.get('errors') or []]


@pytest.mark.parametrize(
    'component',
    [
        pytest.param({'id': 'node_1', 'config': {}}, id='no provider'),
        pytest.param({'id': 'node_1', 'provider': 'remote', 'config': {}}, id='a removed provider'),
        pytest.param({'id': 'node_1', 'provider': 'no_such_node', 'config': {}}, id='an unknown provider'),
        pytest.param('not a component', id='a component that is not an object'),
    ],
)
def test_publish_refuses_a_structural_problem_in_the_engines_own_words(component):
    """
    Validate names it through the engine; publish, which runs no engine, names it in the same sentence.

    Every sentence component_problems writes as the engine's own is compared here with the engine's validate, so a
    change of the engine's wording turns this red rather than leaving publish's message stale.
    """
    published = [entry['message'] for entry in component_problems([component], structural=True)]
    assert len(published) == 1
    assert any(published[0] in message for message in _engine_errors(component)), (published, _engine_errors(component))
    # Validate leaves it to the engine, so it is never named twice there
    assert component_problems([component], structural=False) == []


def test_a_component_with_no_config_is_read_as_an_empty_one_as_a_start_reads_it():
    """
    A start writes every component an empty config when it has none, so neither check refuses a missing one.

    The engine itself refuses a component without a config object, but a start never hands it one: the task file
    gives each component ``{}``. Publish refusing it would refuse a pipeline every start accepts.
    """
    component = {'id': 'node_1', 'provider': 'rocketride.webhook'}

    assert component_problems([component], structural=True) == []
    assert component_problems([component], structural=False) == []


def test_the_engines_missing_marker_sentence_is_the_servers():
    """
    A pipeline without its format marker is refused in one sentence, the server's or the engine's.

    The server refuses it first on every path it owns; the engine refuses it too, where it validates a pipeline the
    server never saw. Both say FORMAT_MARKER_MISSING, word for word.
    """
    from ai.modules.task.pipeline import FORMAT_MARKER_MISSING

    # old shape on purpose: the engine's own refusal of a pipeline without its marker
    unmarked = {
        'source': 'webhook_1',
        'components': [
            {
                'id': 'webhook_1',
                'provider': 'rocketride.webhook',
                'config': {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'},
            }
        ],
    }
    data = IJson.toDict(validatePipeline({'pipeline': unmarked}, []))
    messages = [str(entry.get('message')) for entry in data.get('errors') or []]
    if not any('"schema": 2' in message for message in messages):
        pytest.skip('this engine predates its format-marker rule: it refuses no pipeline for a missing marker')
    # Contained, not equal: the engine's error wrapper may put its own text (the code's location or kind) before the
    # sentence it was given, and the sentence is what both sides share
    assert any(FORMAT_MARKER_MISSING in message for message in messages), messages


def test_the_type_an_older_engine_wrote_is_ignored_at_validate_and_publish_and_another_is_refused():
    """A non-source node carrying its own provider (or null) as "type" passes; another value is an unknown key."""
    for value in (None, 'rocketride.chunker'):
        # old shape on purpose: the root type an older engine wrote, which the resolver skips
        component = {'id': 'chunk_1', 'provider': 'rocketride.chunker', 'config': {'type': value}}
        assert component_problems([component], structural=True) == []
        assert component_problems([component], structural=False) == []
    # old shape on purpose: any other root type, which is refused as an unknown key
    other = {'id': 'chunk_1', 'provider': 'rocketride.chunker', 'config': {'type': 'rocketride.webhook'}}
    [problem] = component_problems([other], structural=True)
    assert 'unknown config key "type"' in problem['message']


def test_a_config_the_schema_refuses_is_refused_at_validate_and_publish_alike():
    # old shape on purpose: the refusal of a key the node does not declare
    component = {'id': 'node_1', 'provider': 'rocketride.webhook', 'config': {'notASetting': 1}}
    at_validate = component_problems([component], structural=False)
    at_publish = component_problems([component], structural=True)
    assert at_validate == at_publish
    assert len(at_validate) == 1 and 'unknown config key "notASetting"' in at_validate[0]['message']


def test_a_component_id_a_run_cannot_address_is_refused_at_validate_and_publish_alike():
    component = {
        'id': 'node.1',
        'provider': 'rocketride.webhook',
        'config': {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'},
    }
    at_validate = component_problems([component], structural=False)
    assert at_validate == component_problems([component], structural=True)
    assert len(at_validate) == 1 and 'is not a valid address segment' in at_validate[0]['message']


def test_a_node_installed_from_the_store_is_checked_by_its_store_schema(monkeypatch):
    """The lookup a start uses: a node the engine does not register, served by the node store, still passes."""
    from ai.common.node_config import node_schema

    webhook = node_schema('rocketride.webhook')
    store = types.SimpleNamespace(schema=lambda provider: webhook if provider == 'store_only_node' else None)
    monkeypatch.setitem(sys.modules, 'ai.modules.task.node_store', store)
    component = {
        'id': 'node_1',
        'provider': 'store_only_node',
        'config': {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'},
    }
    assert component_problems([component], structural=True) == []
    # And its config is still held to that schema
    refused = component_problems([{**component, 'config': {'notASetting': 1}}], structural=True)
    assert len(refused) == 1 and 'unknown config key' in refused[0]['message']
    assert component_checks.node_schema is node_schema


# ============================================================================
# Node rules (a reserved value): applied to the nodes a source reaches
# ============================================================================

_RESERVED_RULE = {
    'values': ['metadata', 'status'],
    'message': 'Result key {keys} is reserved: the result already holds {reserved}. Choose another key.',
}
_RESULT_SCHEMA = {
    'properties': [{'name': 'laneName', 'path': 'laneName', 'type': 'string', 'reserved': _RESERVED_RULE}]
}


def _two_branches():
    """Two sources, each with its own result node; only r2 maps its lane to a reserved key."""
    return {
        'schema': 2,
        'components': [
            {
                'id': 'hook1',
                'provider': 'rocketride.webhook',
                'config': {'mode': 'Source', 'type': 'rocketride.webhook'},
            },
            {
                'id': 'hook2',
                'provider': 'rocketride.webhook',
                'config': {'mode': 'Source', 'type': 'rocketride.webhook'},
            },
            {
                'id': 'r1',
                'provider': 'rocketride.result',
                'config': {'laneName': 'my_text'},
                'input': [{'lane': 'text', 'from': 'hook1'}],
            },
            {
                'id': 'r2',
                'provider': 'rocketride.result',
                'config': {'laneName': 'metadata'},
                'input': [{'lane': 'text', 'from': 'hook2'}],
            },
        ],
    }


def _walk(pipeline, source):
    """A stand-in for the engine's walk over input lanes, for the unit cases (the engine-backed cases use the real one)."""
    reached, changed = {source}, True
    while changed:
        changed = False
        for component in pipeline['components']:
            if component['id'] not in reached and any(i['from'] in reached for i in component.get('input') or []):
                reached.add(component['id'])
                changed = True
    return {'components': [{'id': cid} for cid in sorted(reached)], 'hash': ''}


def test_node_rules_apply_only_to_the_nodes_the_source_reaches(monkeypatch):
    from ai.modules.task import component_checks, engine_key

    monkeypatch.setattr(engine_key, 'pipeline_stack', _walk)
    monkeypatch.setattr(
        component_checks, 'node_schema', lambda p: _RESULT_SCHEMA if p == 'rocketride.result' else {'properties': []}
    )
    pipeline = _two_branches()

    from_hook1 = component_checks.node_rule_problems(
        pipeline['components'], component_checks.reached_ids(pipeline, ['hook1'])
    )
    from_hook2 = component_checks.node_rule_problems(
        pipeline['components'], component_checks.reached_ids(pipeline, ['hook2'])
    )

    assert from_hook1 == []
    assert from_hook2 == [
        {
            'id': 'r2',
            'message': "rocketride.result: Result key 'metadata' is reserved: the result already holds metadata, "
            'status. Choose another key.',
        }
    ]


def test_a_node_rule_reads_a_config_that_still_carries_the_engine_written_type(monkeypatch):
    # Failing first: the rule pass resolved without the provider, so a config carrying the root `type` an older
    # engine wrote (the component's own provider) did not resolve and its reserved key was never checked
    from ai.modules.task import component_checks, engine_key

    monkeypatch.setattr(engine_key, 'pipeline_stack', _walk)
    monkeypatch.setattr(
        component_checks, 'node_schema', lambda p: _RESULT_SCHEMA if p == 'rocketride.result' else {'properties': []}
    )
    pipeline = _two_branches()
    pipeline['components'][3]['config'] = {'type': 'rocketride.result', 'laneName': 'metadata'}

    problems = component_checks.node_rule_problems(
        pipeline['components'], component_checks.reached_ids(pipeline, ['hook2'])
    )

    assert problems == [
        {
            'id': 'r2',
            'message': "rocketride.result: Result key 'metadata' is reserved: the result already holds metadata, "
            'status. Choose another key.',
        }
    ]


def test_a_response_lane_remapped_from_a_reserved_key_passes_the_reached_node_check(monkeypatch):
    # Failing first: the rule judged every entry of the response node's lanes, while the node keeps the last
    # complete entry per lane, so a lane remapped from a reserved key to an ordinary one was refused at publish.
    # The real response services file (lanes keyed by laneId) is read here; only the walk is a stand-in
    from ai.modules.task import component_checks, engine_key

    monkeypatch.setattr(engine_key, 'pipeline_stack', _walk)

    def pipeline(lanes):
        return {
            'schema': 2,
            'components': [
                {
                    'id': 'hook1',
                    'provider': 'rocketride.webhook',
                    'config': {'mode': 'Source', 'type': 'rocketride.webhook'},
                },
                {
                    'id': 'r1',
                    'provider': 'rocketride.response',
                    'config': {'lanes': lanes},
                    'input': [{'lane': 'text', 'from': 'hook1'}],
                },
            ],
        }

    def problems(lanes):
        built = pipeline(lanes)
        reached = component_checks.reached_ids(built, ['hook1'])
        return component_checks.node_rule_problems(built['components'], reached)

    assert problems([{'laneId': 'text', 'laneName': 'metadata'}, {'laneId': 'text', 'laneName': 'my_text'}]) == []
    [refused] = problems([{'laneId': 'text', 'laneName': 'my_text'}, {'laneId': 'text', 'laneName': 'metadata'}])
    assert refused['id'] == 'r1' and "'metadata' is reserved" in refused['message']


def test_a_walk_that_cannot_resolve_gives_no_node_rules_and_raises_nothing(monkeypatch):
    from ai.modules.task import component_checks, engine_key

    def broken(pipeline, source):
        raise ValueError('component r9 names provider nowhere')

    monkeypatch.setattr(engine_key, 'pipeline_stack', broken)

    reached = component_checks.reached_ids(_two_branches(), ['hook1'])

    assert reached == set()
    assert component_checks.node_rule_problems(_two_branches()['components'], reached) == []


def test_with_no_engine_to_walk_with_no_node_rule_is_applied(monkeypatch):
    from ai.modules.task import component_checks, engine_key

    monkeypatch.setattr(engine_key, 'pipeline_stack', lambda pipeline, source: None)

    assert component_checks.reached_ids(_two_branches(), ['hook2']) is None
    assert component_checks.node_rule_problems(_two_branches()['components'], None) == []


def test_a_published_pipe_is_entered_by_every_source():
    from ai.modules.task.component_checks import entry_sources

    pipeline = {**_two_branches(), 'source': 'hook2'}

    assert entry_sources(pipeline) == ['hook1', 'hook2']
    assert entry_sources({'source': 'x', 'components': []}) == ['x']
