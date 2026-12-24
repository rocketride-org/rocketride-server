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
from typing import List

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


def test_every_source_is_walked_by_the_engine_in_one_call(monkeypatch):
    """
    The nodes any source reaches, data consumers and control-invoked ones alike, from one engine walk, whatever the
    number of sources: the same set the walks from each source give.
    """
    from ai.modules.task import engine_key

    real = engine_key.pipeline_stack
    if real({'components': []}, '') is None:
        pytest.skip('the engine walk is not loaded')
    pipeline = _two_branches()
    pipeline['components'] += [
        {'id': 'tool', 'provider': 'result', 'config': {}, 'control': [{'classType': 'tool', 'from': 'r2'}]},
        {'id': 'after_tool', 'provider': 'result', 'config': {}, 'input': [{'lane': 'text', 'from': 'tool'}]},
        {'id': 'orphan', 'provider': 'result', 'config': {}},
    ]
    each = set()
    for source in ('hook1', 'hook2'):
        each.update(entry['id'] for entry in real(pipeline, source)['components'])
    calls = []

    def counted(spec, source):
        calls.append(source)
        return real(spec, source)

    monkeypatch.setattr(engine_key, 'pipeline_stack', counted)

    reached = component_checks.reached_ids(pipeline, ['hook1', 'hook2'])

    assert reached == each == {'hook1', 'hook2', 'r1', 'r2', 'tool', 'after_tool'}
    assert len(calls) == 1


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


def _lane(component_id, upstream, provider='rocketride.prompt'):
    """A component fed on the questions lane by ``upstream``."""
    return {'id': component_id, 'provider': provider, 'config': {}, 'input': [{'lane': 'questions', 'from': upstream}]}


def test_the_depth_is_the_longest_run_of_lanes_and_each_component_past_the_limit_is_named_once():
    """A short branch beside a long one does not hide the long one; the first component past the limit is named."""
    from ai.modules.task.component_checks import MAX_BIND_DEPTH, chain_depth_problems

    components = [{'id': 'hook', 'provider': 'rocketride.webhook', 'config': {'mode': 'Source'}}]
    for index in range(1, MAX_BIND_DEPTH + 3):
        components.append(_lane(f'p{index}', components[-1]['id']))
    # A shortcut from the source to the end of the chain: the long path is still taken
    components[-1]['input'].append({'lane': 'questions', 'from': 'hook'})

    problems = chain_depth_problems({'components': components}, ['hook'])

    assert [entry['id'] for entry in problems] == [f'p{MAX_BIND_DEPTH + 1}']
    assert f'more than {MAX_BIND_DEPTH} nested lane calls' in problems[0]['message']


def test_a_cycle_of_lanes_is_followed_past_the_limit_and_ends():
    """Data that goes round a cycle nests a call per turn, so the cycle is named rather than walked forever."""
    from ai.modules.task.component_checks import chain_depth_problems

    pipeline = {
        'components': [
            {'id': 'hook', 'provider': 'rocketride.webhook', 'config': {'mode': 'Source'}},
            {
                **_lane('a', 'hook'),
                'input': [{'lane': 'questions', 'from': 'hook'}, {'lane': 'questions', 'from': 'b'}],
            },
            _lane('b', 'a'),
        ]
    }

    assert {entry['id'] for entry in chain_depth_problems(pipeline, ['hook'])} <= {'a', 'b'}
    assert chain_depth_problems(pipeline, ['hook'])


def test_a_pipe_is_entered_by_a_named_or_marked_source_or_a_source_node():
    """Only a pipe with none of the three is one no start can enter."""
    from ai.modules.task.component_checks import NO_SOURCE_REFUSED, no_source_problem

    prompt = {'id': 'prompt_1', 'provider': 'rocketride.prompt', 'config': {}}
    # A source node with no mode marked: an address naming it starts it
    unmarked = {'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {}}

    assert no_source_problem({'components': [prompt]}) == NO_SOURCE_REFUSED
    assert no_source_problem({'components': [prompt, unmarked]}) is None
    assert no_source_problem({'components': [{**prompt, 'config': {'mode': 'Source'}}]}) is None
    assert no_source_problem({'source': 'prompt_1', 'components': [prompt]}) is None


def test_the_engines_validate_is_run_on_the_pipe_as_a_start_reads_it():
    """A duplicate id is the engine's refusal; a component with no config is given the empty one a start writes."""
    from ai.modules.task.component_checks import engine_problems

    hook = {
        'id': 'webhook_1',
        'provider': 'rocketride.webhook',
        'config': {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'},
    }
    no_config = {
        'id': 'prompt_1',
        'provider': 'rocketride.prompt',
        'input': [{'lane': 'questions', 'from': 'webhook_1'}],
    }

    assert engine_problems({'schema': 2, 'source': 'webhook_1', 'components': [hook, no_config]}) == []
    duplicated = engine_problems({'schema': 2, 'components': [hook, dict(hook)]})
    assert [entry['message'] for entry in duplicated] == ['Duplicate component webhook_1']


#: The canvas's webhook source, the entry of every shape below
_HOOK = {
    'id': 'webhook_1',
    'provider': 'rocketride.webhook',
    'config': {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'},
}


@pytest.mark.parametrize(
    ('pipeline', 'message'),
    [
        pytest.param(
            {
                'components': [
                    _HOOK,
                    {'id': 'p', 'provider': 'rocketride.prompt', 'input': [{'lane': 'questions', 'from': 'ghost'}]},
                ]
            },
            'Component p input references unknown component id: ghost',
            id='an input naming no component',
        ),
        pytest.param(
            {
                'components': [
                    _HOOK,
                    {'id': 'p', 'provider': 'rocketride.prompt', 'control': [{'classType': 'llm', 'from': 'ghost'}]},
                ]
            },
            'Component p control references unknown component id: ghost',
            id='a control naming no component',
        ),
        pytest.param(
            {'source': 'ghost', 'components': [_HOOK]},
            "'pipeline.source' references unknown component id: ghost",
            id='a source naming no component',
        ),
        pytest.param(
            {
                'components': [
                    _HOOK,
                    {'id': 'p', 'provider': 'rocketride.prompt', 'input': [{'lane': 'nope', 'from': 'webhook_1'}]},
                ]
            },
            'Component p input has unknown lane nope',
            id='an unknown lane',
        ),
        pytest.param(
            {'components': [_HOOK, {'id': 'p', 'provider': 'rocketride.prompt', 'input': {'lane': 'questions'}}]},
            'Component p input must be an array',
            id='malformed structure',
        ),
    ],
)
def test_every_shape_error_the_engine_names_refuses(pipeline, message):
    """A shape no start can load is refused, in the engine's own sentence."""
    from ai.modules.task.component_checks import engine_problems

    assert [entry['message'] for entry in engine_problems({'schema': 2, **pipeline})] == [message]


@pytest.mark.parametrize(
    'component',
    [
        pytest.param(
            {
                'id': 'p',
                'provider': 'rocketride.prompt',
                'config': {},
                'input': [{'lane': 'image', 'from': 'webhook_1'}],
            },
            id='a lane its node does not take',
        ),
        pytest.param(
            {
                'id': 'p',
                'provider': 'rocketride.prompt',
                'config': {},
                'input': [{'lane': 'questions', 'from': 'webhook_1'}],
                'control': [{'classType': 'llm', 'from': 'webhook_1'}],
            },
            id='a control classType that is not its node class',
        ),
    ],
)
def test_a_wiring_fault_validate_names_is_no_refusal(component):
    """The engine's wiring pass never stops a run, so what only it names does not refuse a pipe that starts."""
    from ai.modules.task.component_checks import engine_problems

    pipeline = {'schema': 2, 'source': 'webhook_1', 'components': [_HOOK, component]}

    # The engine's validate does name it, on the component at fault
    named = IJson.toDict(validatePipeline({'pipeline': pipeline}, [])).get('errors') or []
    assert [entry.get('id') for entry in named] == ['p']
    assert engine_problems(pipeline) == []


def _adversarial(sources, layers, width, tail):
    """
    ``sources`` marked sources feeding one hub, ``layers`` fully connected layers of ``width`` after it, then a
    chain of ``tail`` components after the last layer's first node.
    """
    components = [
        {'id': f's{index}', 'provider': 'rocketride.webhook', 'config': {'mode': 'Source'}} for index in range(sources)
    ]
    components.append(
        {
            'id': 'hub',
            'provider': 'rocketride.prompt',
            'input': [{'lane': 'questions', 'from': f's{i}'} for i in range(sources)],
        }
    )
    previous = ['hub']
    for layer in range(layers):
        current = [f'l{layer}_{index}' for index in range(width)]
        for node in current:
            components.append(
                {
                    'id': node,
                    'provider': 'rocketride.prompt',
                    'input': [{'lane': 'questions', 'from': up} for up in previous],
                }
            )
        previous = current
    upstream = previous[0]
    for index in range(tail):
        components.append(
            {'id': f't{index}', 'provider': 'rocketride.prompt', 'input': [{'lane': 'questions', 'from': upstream}]}
        )
        upstream = f't{index}'
    return {'components': components}


def test_every_source_is_measured_in_one_walk():
    """
    A thousand sources over one wide graph cost one walk, not one per source, and the first component past the limit
    is still named with a real source.
    """
    import time

    from ai.modules.task.component_checks import MAX_BIND_DEPTH, chain_depth_problems

    pipeline = _adversarial(sources=1000, layers=9, width=30, tail=60)
    sources = [f's{index}' for index in range(1000)]

    # The cost of measuring from one source, the yardstick for this machine's speed
    started = time.perf_counter()
    alone = chain_depth_problems(pipeline, sources[:1])
    one = time.perf_counter() - started
    started = time.perf_counter()
    problems = chain_depth_problems(pipeline, sources)
    every = time.perf_counter() - started

    # Depth: hub 1, layers 2..10, the tail from 11: the one at depth 65 is t54, whichever source is measured
    assert [entry['id'] for entry in problems] == [entry['id'] for entry in alone] == ['t54']
    assert 'the data of source s' in problems[0]['message']
    assert f'more than {MAX_BIND_DEPTH} nested lane calls' in problems[0]['message']
    # A thousand sources cost about what one does, never a walk each (a walk each is about 1000 times one). The
    # floor leaves room for a loaded runner's pauses: one walk of every source takes about a millisecond
    assert every < max(10 * one, 0.25) and every < 1.0, (every, one)


def test_a_pipeline_too_large_to_measure_is_refused_without_a_walk():
    """Far more lane inputs than any canvas draws: one refusal saying so, not a walk of the whole graph."""
    from ai.modules.task.component_checks import chain_depth_problems

    # One source fanned out to a hundred wide layers: shallow, so only the size is wrong with it
    pipeline = _adversarial(sources=1, layers=3, width=200, tail=0)

    problems = chain_depth_problems(pipeline, ['s0'])

    assert len(problems) == 1 and 'id' not in problems[0]
    assert 'lane inputs' in problems[0]['message']


def test_a_component_is_measured_from_a_source_node_when_nothing_marks_one():
    """
    A pipe entered only by naming its source node, with no ``source`` and no ``mode: Source``, is measured from that
    node: its sources for the checks are its source nodes.
    """
    from ai.modules.task.component_checks import no_source_problem

    unmarked = {'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {}}
    pipeline = {'components': [unmarked, _lane('p1', 'webhook_1')]}

    assert no_source_problem(pipeline) is None
    assert component_checks.start_sources(pipeline) == ['webhook_1']
    # A default beside it does not hide it: an address naming it still starts there
    assert component_checks.start_sources({**pipeline, 'source': 'p1'}) == ['p1', 'webhook_1']


def test_publish_measures_every_source_node_an_address_can_name_beside_the_default():
    """
    A default source does not hide another source node: an address naming that one starts there, so a chain past the
    engine's depth from it refuses the pipe.
    """
    from ai.modules.task.component_checks import MAX_BIND_DEPTH, publish_problem

    # hook1 is the default; hook2, unmarked, feeds a chain one past the engine's depth
    components = [
        {'id': 'hook1', 'provider': 'rocketride.webhook', 'config': {}},
        {'id': 'hook2', 'provider': 'rocketride.webhook', 'config': {}},
    ]
    for index in range(1, MAX_BIND_DEPTH + 2):
        components.append(_lane(f'p{index}', components[-1]['id']))

    problem = publish_problem({'schema': 2, 'source': 'hook1', 'components': components})

    assert problem is not None and 'the data of source hook2' in problem, problem


@pytest.mark.parametrize('config', [{'mode': 'Source', 'type': 'chat'}, {'type': 'chat'}])
def test_publish_checks_the_type_of_every_source_a_start_can_name(config):
    """
    A published pipe may be started from any of its sources, and a start refuses a source whose type is not its
    node's full name, so publish refuses it too: a marked source and an unmarked source node beside the default.
    """
    from ai.modules.task.component_checks import publish_problem

    chat = {'id': 'chat_1', 'provider': 'rocketride.chat', 'config': config}
    pipeline = {'schema': 2, 'source': 'webhook_1', 'components': [dict(_HOOK), chat]}

    assert publish_problem(pipeline) == (
        'Pipeline component "chat_1" is a source whose "type" is "chat": write the node\'s full name there too, '
        '"rocketride.chat"'
    )
    # Named in full there, the same pipe is published
    chat['config'] = {**config, 'type': 'rocketride.chat'}
    assert publish_problem(pipeline) is None


def test_the_source_type_check_reads_the_components_once_for_any_number_of_sources(monkeypatch):
    """A pipe of many source nodes is checked in one pass: the last source's bare type is still the one refused."""
    from ai.modules.task import pipeline as pipeline_module

    hooks = [{'id': f'hook{index}', 'provider': 'rocketride.webhook', 'config': {}} for index in range(200)]
    hooks[-1]['config'] = {'type': 'webhook'}
    passes = []
    checked = pipeline_module.node_name_problem
    monkeypatch.setattr(
        component_checks, 'node_name_problem', lambda *args, **kwargs: passes.append(1) or checked(*args, **kwargs)
    )

    problem = component_checks.source_type_problem({'schema': 2, 'source': 'hook0', 'components': hooks})

    assert problem is not None and '"hook199" is a source whose "type" is "webhook"' in problem, problem
    assert len(passes) == 1


def test_every_number_json_cannot_hold_is_named_by_its_place():
    """NaN and the infinities, at any depth, in a component or the pipeline's own fields; a bool and a finite number pass."""
    from ai.modules.task.pipeline import non_finite_number_errors

    pipeline = {
        'components': [
            {'id': 'llm_1', 'config': {'temperature': float('nan'), 'top': [1.5, float('inf')], 'on': True}}
        ],
        'viewport': {'zoom': float('-inf'), 'x': 0},
    }

    named = [entry['message'].split(' holds ')[0] for entry in non_finite_number_errors(pipeline)]

    assert named == ['llm_1: config.temperature', 'llm_1: config.top[1]', 'pipeline: viewport.zoom']
    assert non_finite_number_errors({'components': [{'id': 'a', 'config': {'n': 1e308}}]}) == []


#: A sticky note as the canvas keeps it in a pipeline's components
_NOTE = {
    'id': 'annotation_1',
    'provider': 'annotation',
    'config': {'content': 'why this pipeline exists'},
    'ui': {'nodeType': 'annotation'},
}


def test_a_pipe_with_a_note_on_its_canvas_may_be_published_and_keeps_the_note():
    """
    A note is no node: publish judges the pipe without it, and the document handed in still holds it.

    The canvas saves a sticky note among the components. Publish refused such a pipe with "names provider
    annotation, which is not a service on this engine".
    """
    from ai.modules.task.component_checks import publish_problem

    response = {
        'id': 'response_1',
        'provider': 'rocketride.response',
        'config': {},
        'input': [{'lane': 'text', 'from': 'webhook_1'}],
    }
    pipeline = {'schema': 2, 'source': 'webhook_1', 'components': [dict(_HOOK), response, dict(_NOTE)]}

    assert publish_problem(pipeline) is None
    # The artifact is the caller's document: its note is still there
    assert [component['id'] for component in pipeline['components']] == ['webhook_1', 'response_1', 'annotation_1']


def test_only_the_provider_makes_a_note():
    """Another unknown provider is refused as before, whatever its ui says; a note is told by its provider alone."""
    from ai.modules.task.component_checks import publish_problem

    odd = {'id': 'odd_1', 'provider': 'rocketride.anotation', 'config': {}, 'ui': {'nodeType': 'annotation'}}

    problem = publish_problem({'schema': 2, 'source': 'webhook_1', 'components': [dict(_HOOK), odd]})

    assert problem is not None and 'names provider rocketride.anotation' in problem, problem


def test_a_number_json_cannot_hold_inside_a_note_still_refuses_the_pipe():
    """
    The artifact is the whole document, notes included, so every number in it is checked, a note's too.

    The pipe was judged without its notes from its first check on, so an infinity inside a note (an uploaded file's
    ``1e400``) passed publish and was written into the stored version as text no JSON reader takes.
    """
    from ai.modules.task.component_checks import publish_problem

    note = {**_NOTE, 'config': {'content': 'a note', 'width': float('inf')}}
    pipeline = {'schema': 2, 'source': 'webhook_1', 'components': [dict(_HOOK), note]}

    problem = publish_problem(pipeline)

    assert problem is not None and 'annotation_1: config.width' in problem, problem


def test_tool_pipe_is_refused_as_top_level_source_at_publish():
    """Pipeline Tool (tool_pipe) is an inline tool filter with no IEndpoint and is refused as a top-level source."""
    import rocketlib
    from ai.modules.task.component_checks import publish_problem, source_endpoint_problems

    # Its service definition declares no sourceKind (it is not a source node)
    defn = rocketlib.IJson.toDict(rocketlib.getServiceDefinition('rocketride.tool_pipe'))
    assert 'sourceKind' not in defn

    tool_pipe = {'id': 'run', 'provider': 'rocketride.tool_pipe', 'config': {'tool_description': 'qa'}}
    prompt = {
        'id': 'prompt_1',
        'provider': 'rocketride.prompt',
        'config': {},
        'input': [{'lane': 'text', 'from': 'run'}],
    }

    # Named as top-level source -> refused, as no source (the sentence validate and a start give for it too)
    problem = publish_problem({'schema': 2, 'source': 'run', 'components': [tool_pipe, prompt]})
    assert problem is not None and 'is not a source' in problem and '"run"' in problem, problem

    # Marked mode: Source -> refused too via start_sources
    marked = {**tool_pipe, 'config': {'mode': 'Source'}}
    marked_pipe = {'schema': 2, 'components': [marked]}
    assert source_endpoint_problems(marked_pipe, [marked['id']])

    # Case-insensitive provider name -> refused too
    upper = {'id': 'run', 'provider': 'ROCKETRIDE.TOOL_PIPE', 'config': {}}
    assert source_endpoint_problems({'schema': 2, 'source': 'run', 'components': [upper]}, ['run'])

    # Inline tool_pipe alongside a real source node -> allowed
    inline_pipe = {'schema': 2, 'source': 'webhook_1', 'components': [dict(_HOOK), tool_pipe]}
    assert publish_problem(inline_pipe) is None


@pytest.mark.asyncio
async def test_http_pipe_validate_and_app_deploy_and_schedule_refuse_tool_pipe_source(monkeypatch):
    """HTTP /pipe/validate, app bundle deploy, and deploy schedule/resume guards all refuse tool_pipe as source."""
    import io
    import json
    import zipfile

    from ai.account import account, app_deploy
    from ai.modules.pipe.pipe_validate import pipe_Validate
    from ai.modules.task import node_store
    from ai.modules.task.commands.cmd_pipe import DeployPipeCommands

    async def no_nodes(_acct, _pipeline, strict=True):
        return {}

    monkeypatch.setattr(node_store, 'resolve', no_nodes)

    tool_pipe = {'id': 'run', 'provider': 'rocketride.tool_pipe', 'config': {'tool_description': 'qa'}}
    pipe_with_tool_source = {'schema': 2, 'source': 'run', 'components': [tool_pipe]}

    # 1. HTTP POST /pipe/validate refuses tool_pipe as source
    http_res = await pipe_Validate(None, pipe_with_tool_source)
    http_body = json.loads(http_res.body)
    http_errors = (http_body.get('data') or {}).get('errors') or []
    # Refused once, as no source (the sentence publish and a start give); the Pipeline Tool's own entry is not added
    refused = [e for e in http_errors if e.get('id') == 'run']
    assert len(refused) == 1 and 'is not a source' in str(refused[0].get('message')), http_body

    # 2. App bundle deploy (unmarked_pipe) refuses a .pipe whose source is tool_pipe
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('pipes/bad.pipe', json.dumps({'pipeline': pipe_with_tool_source}))
    buf.seek(0)
    with zipfile.ZipFile(buf, 'r') as zf:
        app_err = app_deploy.unmarked_pipe(zf, [{'path': 'pipes/bad.pipe'}])
    assert app_err is not None and 'inline tool filter' in app_err, app_err

    # 3. Schedule / run-now / resume guards refuse an inline tool_pipe component id on a valid published pipe
    published_inline = {'schema': 2, 'source': 'webhook_1', 'components': [dict(_HOOK), tool_pipe]}

    async def fake_get(_org, _team, _pid):
        return {'version': 1, 'state': 'active', 'schedules': {'run': {'cron': '0 3 * * *'}}}

    async def fake_artifact(_org, _pid, _ver):
        return published_inline

    monkeypatch.setattr(account, 'deployments_get', fake_get)
    monkeypatch.setattr(account, 'deployments_artifact', fake_artifact)

    cmd = DeployPipeCommands.__new__(DeployPipeCommands)
    with pytest.raises(ValueError, match='inline tool filter'):
        await cmd._require_source_in_artifact('org-1', 'team-1', 'acme.pipe', 'run', unattended=True, fires='schedule')
    with pytest.raises(ValueError, match='inline tool filter'):
        await cmd._require_source_in_artifact('org-1', 'team-1', 'acme.pipe', 'run', unattended=True, fires='run')
    with pytest.raises(ValueError, match='inline tool filter'):
        await cmd._require_resumable('org-1', 'team-1', 'acme.pipe', 'run')
    # Clearing a schedule (fires=None) is always allowed so a stale schedule can be removed
    cleared_dep = await cmd._require_source_in_artifact('org-1', 'team-1', 'acme.pipe', 'run', fires=None)
    assert cleared_dep['version'] == 1


@pytest.mark.asyncio
async def test_build_spec_refuses_tool_pipe_as_top_level_source(monkeypatch):
    """The start door (use / _build_spec) refuses tool_pipe as top-level source before launching an engine."""
    from types import SimpleNamespace

    from ai.modules.task import node_store
    from ai.modules.task.task_server import TaskServer
    from ai.modules.task.types import TaskError

    async def no_nodes(_owner, _pipeline):
        return {}, {}

    async def no_reqs(_pipeline, _records):
        return {}

    monkeypatch.setattr(node_store, 'resolve_kinds', no_nodes)
    monkeypatch.setattr(node_store, 'run_requirements', no_reqs)

    ts = TaskServer.__new__(TaskServer)
    control = SimpleNamespace(
        pipeline={
            'schema': 2,
            'project_id': 'ptool1',
            'source': 'run',
            'components': [{'id': 'run', 'provider': 'rocketride.tool_pipe', 'config': {}}],
        },
        source='run',
        provider='rocketride.tool_pipe',
        nodes={},
        platform_nodes={},
        node_requirements={},
        # A sent pipeline's run: no publication, so require_publisher does not ask
        caller_id='user-1',
        deployment=None,
    )

    with pytest.raises(TaskError) as exc_info:
        await ts._build_spec(control, {}, owner_account=None)
    assert exc_info.value.code == TaskError.INVALID_ARGUMENT
    assert exc_info.value.field == 'source'
    assert 'inline tool filter' in str(exc_info.value)


def test_cached_schema_reuses_index_and_invalidates_on_mutation():
    """Regression for R07-C07-03-b2: _CachedSchema avoids re-indexing on repeat resolves and invalidates on mutation."""
    from rocketlib.config import _CachedSchema, _index_schema

    schema = _CachedSchema({'properties': [{'name': 'a', 'path': 'a', 'type': 'string'}]})
    first = _index_schema(schema)
    second = _index_schema(schema)
    assert first is second
    assert 'a' in first.leaves

    # Top-level mutation invalidates the cached index
    schema['properties'] = [{'name': 'b', 'path': 'b', 'type': 'string'}]
    third = _index_schema(schema)
    assert third is not first
    assert 'b' in third.leaves and 'a' not in third.leaves


def test_node_schema_caches_builtin_schemas_case_insensitively(monkeypatch):
    """Regression for R07-C07-03-b2: built-in schemas are cached case-insensitively, and the cache alone decides."""
    from ai.common import node_config

    s1 = node_config.node_schema('rocketride.webhook')
    if s1 is None:
        pytest.skip('rocketride.webhook not registered on this engine')
    s2 = node_config.node_schema('rocketride.webhook')
    s3 = node_config.node_schema('RocketRide.Webhook')
    assert s1 is s2
    assert s1 is s3

    # A schema cached is served without asking the engine again; cleared, the engine is asked
    custom = {'properties': [{'name': 'only_test', 'path': 'only_test', 'type': 'string'}]}
    monkeypatch.setattr(node_config, 'getServiceSchema', lambda provider: custom)
    assert node_config.node_schema('rocketride.webhook') is s1
    node_config._BUILTIN_SCHEMA_CACHE.clear()
    assert node_config.node_schema('rocketride.webhook') == custom


def test_service_credential_scope_memoizes_the_declaration_per_provider(monkeypatch):
    """Regression for R07-C07-03-b2: repeated providers (any casing) compute credential_decl once; when still varies."""
    from ai.common import node_config
    from ai.modules.task import task_credentials

    if node_config.node_schema('rocketride.llm_anthropic') is None:
        pytest.skip('rocketride.llm_anthropic not registered on this engine')

    calls = []
    real = task_credentials.credential_decl

    def counting(service, schema):
        calls.append(service.get('protocol'))
        return real(service, schema)

    monkeypatch.setattr(task_credentials, 'credential_decl', counting)
    providers = ['rocketride.llm_anthropic' if i % 2 == 0 else 'RocketRide.LLM_Anthropic' for i in range(25)]
    with task_credentials._service_credential_scope():
        decls = [task_credentials.node_credential(provider, {'profile': 'default'}) for provider in providers]
    assert all(decl is not None for decl in decls)
    assert len(calls) == 1

    # Outside a pass nothing is kept: each read computes it again
    task_credentials.service_credential('rocketride.llm_anthropic')
    assert len(calls) == 2

    # A when-conditioned declaration still evaluates per component while memoizing service_credential
    when_decl = task_credentials.CredentialDecl(type='anthropic', when=(('model', ('claude-sonnet-4-6',)),))
    when_calls = []
    monkeypatch.setattr(task_credentials, 'credential_decl', lambda service, schema: when_calls.append(1) or when_decl)
    with task_credentials._service_credential_scope():
        applied = [
            task_credentials.node_credential('rocketride.llm_anthropic', {'model': model})
            for model in ('claude-sonnet-4-6', 'claude-opus-4-6')
        ]
    assert [decl is not None for decl in applied] == [True, False]
    assert len(when_calls) == 1


def test_component_problems_and_publish_problem_cap_large_refusals():
    """Regression for R07-C07-03-b1: component_problems, publish_problem, and field errors stay bounded."""
    from ai.common.parameters import MAX_PARAMETER_ERRORS, validate_parameters
    from ai.modules.task.component_checks import (
        MAX_COMPONENT_PROBLEMS,
        _MAX_PUBLISH_ERROR_CHARS,
        _join_problems,
        component_problems,
        publish_problem,
    )
    from ai.modules.task.pipeline import MAX_FIELD_ERRORS, engine_env_macro_errors, non_finite_number_errors

    bad_cfg = {f'unknown_{k}': k for k in range(25)}
    comps = [
        {
            'id': 'webhook_0',
            'provider': 'rocketride.webhook',
            'config': {'mode': 'Source', 'type': 'rocketride.webhook', **bad_cfg},
        }
    ] + [{'id': f'comp_{i}', 'provider': 'rocketride.chunker', 'config': dict(bad_cfg)} for i in range(1, 200)]

    # Exactly MAX_COMPONENT_PROBLEMS bad components emits no truncation marker
    exact = component_problems(comps[:MAX_COMPONENT_PROBLEMS], structural=True)
    assert len(exact) == MAX_COMPONENT_PROBLEMS
    assert all('Additional component problems omitted' not in e['message'] for e in exact)

    # 200 bad components stops at MAX_COMPONENT_PROBLEMS + 1 summary entry
    capped = component_problems(comps, structural=True)
    assert len(capped) == MAX_COMPONENT_PROBLEMS + 1
    assert 'Additional component problems omitted' in capped[-1]['message']

    # publish_problem returns a bounded single string strictly <= _MAX_PUBLISH_ERROR_CHARS
    pub_msg = publish_problem({'schema': 2, 'source': 'webhook_0', 'components': comps})
    assert pub_msg is not None
    assert len(pub_msg) <= _MAX_PUBLISH_ERROR_CHARS
    assert 'omitted' in pub_msg

    # _join_problems strictly honors max_chars even with an oversized first entry and a prefix
    joined = _join_problems(
        [{'message': 'node omitted_1 failed'}, {'message': 'b' * 40}, {'message': 'c' * 40}], max_chars=70
    )
    assert joined.endswith('(additional problems omitted)')
    assert len(joined) <= 70
    oversized = _join_problems([{'message': 'x' * 5000}], max_chars=_MAX_PUBLISH_ERROR_CHARS, prefix='parameters: ')
    assert oversized.startswith('parameters: ')
    assert oversized.endswith('(additional problems omitted)')
    assert len(oversized) <= _MAX_PUBLISH_ERROR_CHARS

    # engine_env_macro_errors and non_finite_number_errors cap at MAX_FIELD_ERRORS + 1
    macro_pipe = {
        'schema': 2,
        'components': [
            {'id': f'c_{i}', 'provider': 'rocketride.prompt', 'config': {'instructions': ['$ENV[SECRET]']}}
            for i in range(MAX_FIELD_ERRORS + 20)
        ],
    }
    macro_errs = engine_env_macro_errors(macro_pipe)
    assert len(macro_errs) == MAX_FIELD_ERRORS + 1
    assert 'Additional field errors omitted' in macro_errs[-1]['message']

    nan_pipe = {
        'schema': 2,
        'components': [
            {'id': f'c_{i}', 'provider': 'rocketride.prompt', 'ui': {'x': float('nan')}}
            for i in range(MAX_FIELD_ERRORS + 20)
        ],
    }
    nan_errs = non_finite_number_errors(nan_pipe)
    assert len(nan_errs) == MAX_FIELD_ERRORS + 1
    assert 'Additional field errors omitted' in nan_errs[-1]['message']

    # validate_parameters caps at MAX_PARAMETER_ERRORS + 1
    bad_params = {f'p_{i}': 'missing.key' for i in range(MAX_PARAMETER_ERRORS + 20)}
    param_errs = validate_parameters({'schema': 2, 'components': [], 'parameters': bad_params})
    assert len(param_errs) == MAX_PARAMETER_ERRORS + 1
    assert 'Additional parameter errors omitted' in param_errs[-1]['message']


# ============================================================================
# Lifecycle regions (control-node sub-pipeline ownership and cycles)
# ============================================================================

_REPO_ROOT = __import__('pathlib').Path(__file__).resolve().parents[6]


@pytest.mark.parametrize(
    ('filename', 'expected_substring'),
    [
        (
            'incorrect-second-start-feeds-subpipe.pipe',
            'reaches node "Prompt" (sub_head) that the main flow owns',
        ),
        (
            'incorrect-second-start-feeds-subpipe-node.pipe',
            'reaches node "Prompt" (sub_mid) that the main flow owns',
        ),
        (
            'incorrect-subpipe-merges-into-main.pipe',
            'reaches node "Prompt" (main_node) that the main flow owns',
        ),
        (
            'incorrect-shared-subpipe-node.pipe',
            'is reachable from two control roots ("Pipeline Tool" (pipe_tool_1) and "Pipeline Tool" (pipe_tool_2))',
        ),
        (
            'incorrect-data-fed-tool-pipe.pipe',
            'drives a sub-pipeline and is also data-fed',
        ),
    ],
)
def test_incorrect_example_pipes_are_refused_by_lifecycle_check_and_publish(filename, expected_substring):
    """Every examples/incorrect pipe is refused at validate (lifecycle_region_problems) and at publish."""
    import json

    from ai.modules.task.component_checks import lifecycle_region_problems, publish_problem

    pipe_path = _REPO_ROOT / 'examples' / 'incorrect' / filename
    pipeline = json.loads(pipe_path.read_text(encoding='utf-8'))

    problems = lifecycle_region_problems(pipeline, [pipeline['source']])
    assert len(problems) == 1
    assert expected_substring in problems[0]['message'], problems

    refusal = publish_problem(pipeline)
    assert refusal is not None and expected_substring in refusal, refusal


@pytest.mark.parametrize('filename', ['tool-pipe-diamond.pipe', 'tool-pipe-nested.pipe'])
def test_valid_tool_pipe_examples_pass_lifecycle_check(filename):
    """Diamond and nested control-node sub-pipelines pass lifecycle_region_problems and publish_problem."""
    import json

    from ai.modules.task.component_checks import lifecycle_region_problems, publish_problem

    pipe_path = _REPO_ROOT / 'examples' / filename
    pipeline = json.loads(pipe_path.read_text(encoding='utf-8'))

    assert lifecycle_region_problems(pipeline, [pipeline['source']]) == []
    assert publish_problem(pipeline) is None


def test_lifecycle_regions_valid_edge_cases_and_subpipe_cycle():
    """Shared tool invoked by two agents and data-fed leaf control pass; cycle inside a sub-pipeline is refused."""
    from ai.modules.task.component_checks import lifecycle_region_problems

    # Same tool invoked by two agents (valid: one control root, one sub-pipeline)
    shared_tool = {
        'schema': 2,
        'components': [
            {'id': 's', 'provider': 'rocketride.chat'},
            {'id': 'a1', 'provider': 'rocketride.prompt', 'input': [{'lane': 'questions', 'from': 's'}]},
            {'id': 'a2', 'provider': 'rocketride.prompt', 'input': [{'lane': 'questions', 'from': 's'}]},
            {
                'id': 'tool',
                'provider': 'rocketride.tool_pipe',
                'control': [{'classType': 'tool', 'from': 'a1'}, {'classType': 'tool', 'from': 'a2'}],
            },
            {'id': 'sub', 'provider': 'rocketride.prompt', 'input': [{'lane': 'text', 'from': 'tool'}]},
            # Data-fed control node with NO sub-pipeline is also valid
            {
                'id': 'leaf_ctrl',
                'provider': 'rocketride.prompt',
                'input': [{'lane': 'questions', 'from': 's'}],
                'control': [{'classType': 'llm', 'from': 'a1'}],
            },
        ],
    }
    assert lifecycle_region_problems(shared_tool, ['s']) == []

    # Cycle inside a control root's sub-pipeline (not reached by data edges from source alone)
    sub_cycle = {
        'schema': 2,
        'components': [
            {'id': 's', 'provider': 'rocketride.chat'},
            {'id': 'a1', 'provider': 'rocketride.prompt', 'input': [{'lane': 'questions', 'from': 's'}]},
            {'id': 'tool', 'provider': 'rocketride.tool_pipe', 'control': [{'classType': 'tool', 'from': 'a1'}]},
            {
                'id': 'c1',
                'provider': 'rocketride.prompt',
                'input': [{'lane': 'text', 'from': 'tool'}, {'lane': 'text', 'from': 'c2'}],
            },
            {'id': 'c2', 'provider': 'rocketride.prompt', 'input': [{'lane': 'text', 'from': 'c1'}]},
        ],
    }
    problems = lifecycle_region_problems(sub_cycle, ['s'])
    assert len(problems) == 1
    assert 'Cycle detected' in problems[0]['message'] and 'tool' in problems[0]['message']


def test_lifecycle_regions_multi_source_does_not_false_reject_disjoint_starts():
    """Two unrelated starts touching the same node (one via tool, one via data) both open cleanly, so neither fails."""
    from ai.modules.task.component_checks import lifecycle_region_problems

    disjoint = {
        'schema': 2,
        'components': [
            {'id': 's1', 'provider': 'rocketride.chat'},
            {'id': 's2', 'provider': 'rocketride.chat'},
            {'id': 'a1', 'provider': 'rocketride.prompt', 'input': [{'lane': 'questions', 'from': 's1'}]},
            {'id': 't1', 'provider': 'rocketride.tool_pipe', 'control': [{'classType': 'tool', 'from': 'a1'}]},
            {
                'id': 'sub',
                'provider': 'rocketride.prompt',
                'input': [{'lane': 'text', 'from': 't1'}, {'lane': 'text', 'from': 's2'}],
            },
        ],
    }
    assert lifecycle_region_problems(disjoint, ['s1', 's2']) == []

    # Add a third source that genuinely violates ownership on its own: must be caught
    with_bad = {
        'components': [
            *disjoint['components'],
            {'id': 's3', 'provider': 'rocketride.chat'},
            {'id': 'a3', 'provider': 'rocketride.prompt', 'input': [{'lane': 'questions', 'from': 's3'}]},
            {'id': 't3', 'provider': 'rocketride.tool_pipe', 'control': [{'classType': 'tool', 'from': 'a3'}]},
            {
                'id': 'bad',
                'provider': 'rocketride.prompt',
                'input': [{'lane': 'text', 'from': 't3'}, {'lane': 'text', 'from': 's3'}],
            },
        ]
    }
    problems = lifecycle_region_problems(with_bad, ['s1', 's2', 's3'])
    assert len(problems) == 1
    assert 't3' in problems[0]['message'] and 'bad' in problems[0]['message']


def test_lifecycle_regions_linear_work_on_adversarial_many_sources_and_roots(monkeypatch):
    """
    Many sources and many control roots cost a bounded number of region checks, never O(|S|*|R|*(V+E)).

    Counts the work instead of timing it: each region check starts with one reachability pass
    (``_region_scope``), so the number of passes and the nodes they reach measure the whole cost.
    """
    from ai.modules.task.component_checks import MAX_CHECKED_INPUTS, lifecycle_region_problems

    passes: List[int] = []
    real_scope = component_checks._region_scope

    def counted_scope(graph, seeds, single_source):
        scope = real_scope(graph, seeds, single_source)
        passes.append(len(scope.reachable))
        return scope

    monkeypatch.setattr(component_checks, '_region_scope', counted_scope)

    # 1) Single source with 400 control roots feeding distinct nodes + a 400-node chain
    components = [{'id': 's0', 'provider': 'rocketride.chat'}]
    prev = 's0'
    for i in range(400):
        cid = f'm{i}'
        components.append({'id': cid, 'provider': 'rocketride.prompt', 'input': [{'lane': 'questions', 'from': prev}]})
        prev = cid
    for i in range(400):
        rid = f'r{i}'
        components.append(
            {'id': rid, 'provider': 'rocketride.tool_pipe', 'control': [{'classType': 'tool', 'from': f'm{i}'}]}
        )
        components.append({'id': f'sub{i}', 'provider': 'rocketride.prompt', 'input': [{'lane': 'text', 'from': rid}]})

    assert lifecycle_region_problems({'components': components}, ['s0']) == []
    # One source: one pass over the 1,201 nodes, whatever the number of control roots
    assert passes == [len(components)]

    # 2) 500 sources feeding one hub with 100 control roots
    multi = [{'id': f's{i}', 'provider': 'rocketride.chat'} for i in range(500)]
    multi.append(
        {
            'id': 'hub',
            'provider': 'rocketride.prompt',
            'input': [{'lane': 'questions', 'from': f's{i}'} for i in range(500)],
        }
    )
    for i in range(100):
        multi.append(
            {'id': f'r{i}', 'provider': 'rocketride.tool_pipe', 'control': [{'classType': 'tool', 'from': 'hub'}]}
        )
        multi.append({'id': f'sub{i}', 'provider': 'rocketride.prompt', 'input': [{'lane': 'text', 'from': f'r{i}'}]})

    passes.clear()
    assert lifecycle_region_problems({'components': multi}, [f's{i}' for i in range(500)]) == []
    # The 500 sources with the same edges are checked once
    assert len(passes) == 1 and passes[0] <= len(multi)

    # 3) Control edge count over MAX_CHECKED_INPUTS is refused without walking
    too_many = {
        'schema': 2,
        'components': [
            {'id': 's0', 'provider': 'rocketride.chat'},
            {
                'id': 'r0',
                'provider': 'rocketride.tool_pipe',
                'control': [{'classType': 'tool', 'from': 's0'}] * (MAX_CHECKED_INPUTS + 1),
            },
        ],
    }
    capped = lifecycle_region_problems(too_many, ['s0'])
    assert len(capped) == 1 and 'control connections' in capped[0]['message']

    # 4) Chained valid multi-source pipeline where s_i's tool feeds s_{i+1}'s main consumer avoids O(N^2) splits
    n_chain = 300
    chain_comps = []
    for i in range(n_chain):
        chain_comps.append({'id': f's{i}', 'provider': 'rocketride.chat'})
        chain_comps.append(
            {'id': f't{i}', 'provider': 'rocketride.tool_pipe', 'control': [{'classType': 'tool', 'from': f's{i}'}]}
        )
    for i in range(n_chain):
        inputs = [{'lane': 'questions', 'from': f's{i}'}]
        if i > 0:
            inputs.append({'lane': 'text', 'from': f't{i - 1}'})
        chain_comps.append({'id': f'c{i}', 'provider': 'rocketride.prompt', 'input': inputs})
    chain_sources = [f's{i}' for i in range(n_chain)]
    passes.clear()
    assert lifecycle_region_problems({'schema': 2, 'components': chain_comps}, chain_sources) == []
    # Peeling one source per check would take n_chain passes of ~len(chain_comps) nodes each (O(N^2));
    # the balanced split separates the chain in a constant number of passes
    assert len(passes) <= 4, passes
    assert sum(passes) <= 3 * len(chain_comps), sum(passes)

    # Also verify shuffled source order (worst-case for alternating neutral split) stays sub-quadratic
    shuffled_sources = [chain_sources[(i * 97) % n_chain] for i in range(n_chain)]
    passes.clear()
    assert lifecycle_region_problems({'schema': 2, 'components': chain_comps}, shuffled_sources) == []
    assert len(passes) < n_chain // 4, len(passes)
    assert sum(passes) <= 8 * len(chain_comps), sum(passes)
