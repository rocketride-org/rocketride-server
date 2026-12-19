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

"""The two identities of a spec, side by side, for the same edits.

The ENGINE KEY is the spec's shape (``engine_key``: providers, wiring, the
source, ``avoidMocks``); controls with one engine key run on one engine. The
GLOBAL KEY is the hash of the control's resolved configuration (``global_key_of``
over ``TaskControl.resolved_caller_config()``: each node's resolved config by
stack index, defaults applied, every value as written);
controls with one global key share one IGlobal per node on that engine.

Every key here is what a real start computes: each spec is started on a fresh
server (``_start``), so no registered control is reused and each pair of keys
comes from its own spec alone. The configs resolve against the small catalog
the sharing tests use (webhook -> prompt).
"""

from __future__ import annotations

import copy
from typing import Any, Dict, Tuple

import pytest

from . import test_task_engine_sharing as sharing
from .test_stack_index import _renamed, needs_engine
from .test_task_engine_sharing import _pipeline, _server, _start

# The sharing module's fixtures, under their own names
catalog = sharing.catalog
engines = sharing.engines
deployments = sharing.deployments
serving = sharing.serving

# =============================================================================
# HELPERS
# =============================================================================


async def _control(pipeline: Dict[str, Any]):
    """
    The control a fresh server starts from ``pipeline``.

    Args:
        pipeline: The spec.

    Returns:
        The started control (its engine on ``task``).
    """
    # A fresh server: nothing registered can answer for this spec, so its
    # control and both keys are computed from it alone
    return await _start(_server(), pipeline)


async def _keys(pipeline: Dict[str, Any]) -> Tuple[str, str]:
    """
    The engine key and the global key a start computes for ``pipeline``.

    Args:
        pipeline: The spec.

    Returns:
        ``(engine key, global key)``.
    """
    # The engine the control holds names the engine key; the control carries its global key
    control = await _control(pipeline)
    return control.task.engine_key, control.global_key


# =============================================================================
# a. WHAT A PERSON SEES, NOT WHAT RUNS
# =============================================================================


@pytest.mark.asyncio
async def test_project_id_names_description_and_layout_change_neither_key(catalog, engines):
    """The project id, the names, the description and the canvas positions are outside both identities."""
    # One spec, then the same spec with every display field changed
    base = _pipeline(instructions=['Be brief.'])
    dressed = copy.deepcopy(base)
    dressed.update({'project_id': 'docBrainElsewhere', 'name': 'Another name', 'description': 'Answers questions.'})
    for index, component in enumerate(dressed['components']):
        component['name'] = f'Step {index}'
        component['ui'] = {'position': {'x': 40 * index, 'y': 12}, 'measured': {'width': 200, 'height': 80}}

    assert await _keys(dressed) == await _keys(base)


# =============================================================================
# b. OTHER COMPONENT IDS, ANOTHER LISTING ORDER
# =============================================================================


@needs_engine
@pytest.mark.asyncio
async def test_other_component_ids_and_listing_order_keep_both_keys(catalog, engines):
    """
    The engine's walk indexes the components by shape, and the opens carry configs by that index.

    The new ids sort the other way round (``a_hook`` before ``z_ask``, where
    ``prompt_1`` sorted before ``webhook_1``), so a config list ordered by id
    would put the two configs in swapped places: only the stack index keeps
    the global key.
    """
    # The same shape written with other ids, and its components listed the other way round
    base = _pipeline(instructions=['Be brief.'])
    rewritten = _renamed(base, source='a_hook', step='z_ask', project_id=base['project_id'])
    rewritten['components'].reverse()

    first, second = await _control(base), await _control(rewritten)

    assert second.task.engine_key == first.task.engine_key
    assert second.global_key == first.global_key
    # Index for index the opens carry the same configs: the source's, then the prompt's
    assert second.caller_config() == first.caller_config()
    assert first.index_map.to_index('webhook_1') == second.index_map.to_index('a_hook') == 0


# =============================================================================
# c. A SPELLED-OUT DEFAULT
# =============================================================================


@pytest.mark.asyncio
async def test_a_spelled_out_default_keeps_both_keys(catalog, engines):
    """
    One resolved configuration, two stored ones: the global key hashes the resolved one.

    The engine key, the control's configuration identity (``config_hash``)
    and the global key are all computed over the RESOLVED config, so a
    default written out and one left out are one key: two such controls
    share one IGlobal set on one engine. What each open carries is still its
    own stored config (``{}`` on one, the default written out on the other);
    the engine resolves both to the same values. Under ONE project id there
    is only one control: the second start is the first control again (the
    same configuration identity), so it shares by being it.
    """
    # The prompt's instructions left out, and written out at their default
    ts = _server()
    omitted = await _start(ts, _pipeline(project_id='omitted'))
    spelled = await _start(
        ts, _pipeline(project_id='spelled', instructions=sharing.DEFAULTS['rocketride.prompt']['instructions'])
    )

    # Two controls on one engine, one configuration identity, one global key
    assert spelled is not omitted and spelled.task is omitted.task
    assert spelled.config_hash == omitted.config_hash
    assert spelled.global_key == omitted.global_key

    # The opens still carry each spec's own stored config
    prompt = omitted.index_map.to_index('prompt_1')
    assert omitted.caller_config()[prompt] == {}
    assert spelled.caller_config()[prompt] == {'instructions': sharing.DEFAULTS['rocketride.prompt']['instructions']}

    # Under the omitted spec's own project id the spelled-out spec is that control
    again = await _start(
        ts, _pipeline(project_id='omitted', instructions=sharing.DEFAULTS['rocketride.prompt']['instructions'])
    )
    assert again is omitted


# =============================================================================
# d. AN ENV THE REQUEST SENDS
# =============================================================================


@pytest.mark.asyncio
async def test_an_env_the_request_sends_changes_neither_key(catalog, engines):
    """An ``env`` a request still sends fills nothing: every start of one spec has the same two keys."""
    # One spec, started with no env and under two values of one variable
    spec = _pipeline(instructions=['Be brief.'])
    plain = await _control(spec)
    dry = await _start(_server(), spec, env={'ROCKETRIDE_TONE': 'dry'})
    warm = await _start(_server(), spec, env={'ROCKETRIDE_TONE': 'warm'})

    assert {control.task.engine_key for control in (plain, dry, warm)} == {plain.task.engine_key}
    assert {control.global_key for control in (plain, dry, warm)} == {plain.global_key}
    # The control keeps no env and its open carries the config as written
    assert not hasattr(dry, 'env') and dry.caller_config() == plain.caller_config()


# =============================================================================
# e. ONE CONFIG VALUE
# =============================================================================


@pytest.mark.asyncio
async def test_one_config_value_apart_moves_only_the_global_key(catalog, engines):
    """Configuration is the control's, never the engine's."""
    # Two specs one instruction apart
    brief = await _keys(_pipeline(instructions=['Be brief.']))
    thorough = await _keys(_pipeline(instructions=['Be thorough.']))

    assert thorough[0] == brief[0]
    assert thorough[1] != brief[1]


# =============================================================================
# f. THE PARAMETERS MAP
# =============================================================================


@pytest.mark.asyncio
async def test_the_parameters_map_changes_neither_key(catalog, engines):
    """The parameters map names what a caller may set per call; it is neither shape nor carried config."""
    # No map, then maps with other names and the same names in another order
    expected = await _keys(_pipeline(instructions=['Be brief.']))
    for parameters in (
        {'tone': 'prompt_1.instructions'},
        {'voice': 'prompt_1.instructions'},
        {'a': 'prompt_1.instructions', 'b': 'prompt_1.instructions'},
        {'b': 'prompt_1.instructions', 'a': 'prompt_1.instructions'},
    ):
        assert await _keys(_pipeline(instructions=['Be brief.'], parameters=parameters)) == expected


# =============================================================================
# g. THE SHAPE
# =============================================================================


@pytest.mark.asyncio
async def test_wiring_provider_source_and_avoid_mocks_each_move_the_engine_key(catalog, engines):
    """Each of these is another engine: what the engine builds, where work enters, which models it may call."""
    # The base spec, then one shape edit at a time
    base = _pipeline()
    rewired = copy.deepcopy(base)
    rewired['components'][1]['input'] = [{'lane': 'text', 'from': 'webhook_1'}]
    other_provider = copy.deepcopy(base)
    other_provider['components'][1]['provider'] = 'rocketride.local_tool'
    other_source = copy.deepcopy(base)
    other_source['source'] = 'prompt_1'
    real_models = dict(copy.deepcopy(base), avoidMocks=True)

    # Every edit is an engine key of its own, apart from the base and from each other
    keys = [(await _keys(spec))[0] for spec in (base, rewired, other_provider, other_source, real_models)]
    assert len(set(keys)) == len(keys)


# =============================================================================
# h. KEY ORDER AND LIST ORDER INSIDE A CONFIG
# =============================================================================


@pytest.mark.asyncio
async def test_key_order_in_a_config_changes_neither_key_and_list_order_moves_the_global_key(catalog, engines):
    """Objects are hashed with sorted keys at every depth; an array's order is its meaning."""
    # One config, its keys inserted in another order at both depths, and its array reversed
    ordered = {'instructions': ['First.', 'Second.'], 'maxTokens': 5, 'style': {'tone': {'warm': 1, 'dry': 0}, 'v': 2}}
    shuffled = {'style': {'v': 2, 'tone': {'dry': 0, 'warm': 1}}, 'maxTokens': 5, 'instructions': ['First.', 'Second.']}
    reversed_list = dict(ordered, instructions=['Second.', 'First.'])

    def spec(config):
        """The webhook -> prompt spec with ``config`` on the prompt."""
        # The sharing pipeline with this prompt config written as given
        pipeline = _pipeline()
        pipeline['components'][1]['config'] = copy.deepcopy(config)
        return pipeline

    # Reordered keys: both keys hold; a reversed array: the engine's holds, the carried config's does not
    base = await _keys(spec(ordered))
    assert await _keys(spec(shuffled)) == base
    flipped = await _keys(spec(reversed_list))
    assert flipped[0] == base[0]
    assert flipped[1] != base[1]
