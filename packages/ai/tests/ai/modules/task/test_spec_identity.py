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
stack index, defaults applied, the control's env values filled in and typed);
controls with one global key share one IGlobal per node on that engine.

Every key here is what a real start computes: each spec is started on a fresh
server (``_start``), so no registered control is reused and each pair of keys
comes from its own spec alone. The configs resolve against the small catalog
the sharing tests use (webhook -> prompt), except for the old-format case,
which needs the engine's own node definitions and its converter.
"""

from __future__ import annotations

import copy
from typing import Any, Dict, Tuple

import pytest
import rocketlib

from ai.egress.keyring import AccountRef, set_keyring_backend
from ai.modules.task.task_server import _require_converted

from . import test_task_engine_sharing as sharing
from .test_credentials import _Egress, _Keyring
from .test_stack_index import _renamed, needs_engine
from .test_task_engine_sharing import _pipeline, _server, _start

# The sharing module's fixtures, under their own names
catalog = sharing.catalog
engines = sharing.engines
deployments = sharing.deployments
serving = sharing.serving

#: The old-format case converts and resolves against the engine's own definitions.
needs_definitions = pytest.mark.skipif(
    rocketlib.getServiceSchema('llm_openai') is None or rocketlib.getServiceSchema('webhook') is None,
    reason='the engine definitions are not loaded',
)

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


@pytest.fixture
def merged_env(deployments, monkeypatch) -> Dict[str, str]:
    """
    The environment chain every start reads: one map the test sets before each start.

    Returns:
        The map; ``get_merged_env`` answers a copy of what it holds when asked.
    """
    # The map the test fills, and the account's chain answering from it
    values: Dict[str, str] = {}

    async def merged(user_id, org_id, team_id):
        """The chain's merged values: whatever the test put in the map."""
        # A copy: the start must not see a later edit of the map
        return dict(values)

    monkeypatch.setattr(deployments, 'get_merged_env', merged)
    return values


async def _control_with_env(merged_env: Dict[str, str], pipeline: Dict[str, Any], env: Dict[str, str]):
    """
    The control a fresh server starts from ``pipeline`` with ``env`` as its environment chain.

    Args:
        merged_env: The ``merged_env`` fixture's map.
        pipeline: The spec.
        env: The values the chain answers for this start.

    Returns:
        The started control.
    """
    # The chain answers exactly ``env`` for this one start
    merged_env.clear()
    merged_env.update(env)
    return await _control(pipeline)


# =============================================================================
# a. THE OLD STORED FORMAT AND THE CURRENT FLAT ONE
# =============================================================================

#: The current flat form of an OpenAI LLM on GPT-5.4: the selector value at its path, defaults never written.
#: It holds no key: the node reaches OpenAI through its connection.
CURRENT_LLM = {'model': 'gpt-5.4'}

#: The same configuration as the old editor stored it: a profile name and a profile-named block,
#: with the key the node held then, which the conversion drops.
LEGACY_LLM_BLOCK = {'profile': 'openai-5-4', 'openai-5-4': {'apikey': 'sk-test'}}

#: The same again with the profile's key written flat beside the profile name.
LEGACY_LLM_FLAT = {'profile': 'openai-5-4', 'apikey': 'sk-test'}

#: The current form as a v3 pipe saved it, while the node still took a key: current but for the key.
CURRENT_LLM_WITH_KEY = {**CURRENT_LLM, 'apikey': 'sk-test'}

#: The connection every person chose for the LLM node.
OPENAI_ROW = AccountRef('row-openai', 'user', 'openai', 'llm', '', {}, ())


@pytest.fixture
def openai_connection():
    """A keyring in which every person chose OPENAI_ROW for every node; removed after."""
    ring = _Keyring(OPENAI_ROW, everyone=OPENAI_ROW.row_id)
    set_keyring_backend(ring)
    yield ring
    set_keyring_backend(None)


async def _proxied_keys(ts, pipeline: Dict[str, Any]) -> Tuple[str, str]:
    """
    The engine key and the global key a start on ``ts`` computes for ``pipeline``.

    The LLM node declares a credential, whose value names its control, so
    the global key of each control is its own: the forms are started on one
    server, where the same spec is the same control.

    Args:
        ts: A server running the egress proxy.
        pipeline: The spec.

    Returns:
        ``(engine key, global key)``.
    """
    control = await _start(ts, pipeline)
    return control.task.engine_key, control.global_key


def _llm_pipeline(config: Dict[str, Any]) -> Dict[str, Any]:
    """
    A webhook -> OpenAI LLM spec on the engine's real nodes, the LLM configured with ``config``.

    Args:
        config: The LLM component's stored config.

    Returns:
        The spec.
    """
    # The one shape every variant shares; only the stored config differs
    return {
        'schema': 2,
        'project_id': 'llmBrain',
        'name': 'LLM brain',
        'source': 'webhook_1',
        'components': [
            {'id': 'webhook_1', 'provider': 'webhook', 'name': 'Hook', 'config': {}},
            {
                'id': 'llm_1',
                'provider': 'llm_openai',
                'name': 'LLM',
                'config': copy.deepcopy(config),
                'input': [{'lane': 'questions', 'from': 'webhook_1'}],
            },
        ],
    }


@needs_definitions
@pytest.mark.asyncio
async def test_an_old_format_spec_converts_to_the_current_ones_engine_key_and_global_key(engines, openai_connection):
    """The start door converts the old format first: what runs, and both keys, are the current spec's."""
    # The old forms are old (the door rewrites them) and the current form is
    # current (left as written), each converting to the current config
    current = _llm_pipeline(CURRENT_LLM)
    assert _require_converted(copy.deepcopy(current)).touched is False
    for legacy in (LEGACY_LLM_BLOCK, LEGACY_LLM_FLAT, CURRENT_LLM_WITH_KEY):
        converted = _require_converted(_llm_pipeline(legacy))
        assert converted.touched is True
        assert converted.pipeline['components'][1]['config'] == CURRENT_LLM

    # Started, every form computes the current spec's two keys
    ts = _server()
    ts._egress = _Egress()
    expected = await _proxied_keys(ts, current)
    assert await _proxied_keys(ts, _llm_pipeline(LEGACY_LLM_BLOCK)) == expected
    assert await _proxied_keys(ts, _llm_pipeline(LEGACY_LLM_FLAT)) == expected
    assert await _proxied_keys(ts, _llm_pipeline(CURRENT_LLM_WITH_KEY)) == expected


# =============================================================================
# b. WHAT A PERSON SEES, NOT WHAT RUNS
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
# c. OTHER COMPONENT IDS, ANOTHER LISTING ORDER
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
# d. A SPELLED-OUT DEFAULT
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
    spelled = await _start(ts, _pipeline(project_id='spelled', instructions=sharing.DEFAULTS['prompt']['instructions']))

    # Two controls on one engine, one configuration identity, one global key
    assert spelled is not omitted and spelled.task is omitted.task
    assert spelled.config_hash == omitted.config_hash
    assert spelled.global_key == omitted.global_key

    # The opens still carry each spec's own stored config
    prompt = omitted.index_map.to_index('prompt_1')
    assert omitted.caller_config()[prompt] == {}
    assert spelled.caller_config()[prompt] == {'instructions': sharing.DEFAULTS['prompt']['instructions']}

    # Under the omitted spec's own project id the spelled-out spec is that control
    again = await _start(ts, _pipeline(project_id='omitted', instructions=sharing.DEFAULTS['prompt']['instructions']))
    assert again is omitted


# =============================================================================
# e. ENVIRONMENT VALUES
# =============================================================================


@pytest.mark.asyncio
async def test_an_env_value_the_spec_names_moves_only_the_global_key(catalog, engines, merged_env):
    """A placeholder's value is the caller's: another value is another IGlobal on the same engine."""
    # One spec naming one variable, started under two values of it
    spec = _pipeline(instructions=['${ROCKETRIDE_TONE}'])
    dry = await _control_with_env(merged_env, spec, {'ROCKETRIDE_TONE': 'dry'})
    warm = await _control_with_env(merged_env, spec, {'ROCKETRIDE_TONE': 'warm'})

    assert warm.task.engine_key == dry.task.engine_key
    assert warm.global_key != dry.global_key


@pytest.mark.asyncio
async def test_an_env_value_the_spec_does_not_name_changes_neither_key(catalog, engines, merged_env):
    """The control keeps only the variables its spec names, so another variable's value never reaches its opens."""
    # The named variable fixed, a variable the spec never names set two ways
    spec = _pipeline(instructions=['${ROCKETRIDE_TONE}'])
    one = await _control_with_env(merged_env, spec, {'ROCKETRIDE_TONE': 'dry', 'ROCKETRIDE_OTHER': 'one'})
    two = await _control_with_env(merged_env, spec, {'ROCKETRIDE_TONE': 'dry', 'ROCKETRIDE_OTHER': 'two'})

    assert (two.task.engine_key, two.global_key) == (one.task.engine_key, one.global_key)
    assert one.env == two.env == {'ROCKETRIDE_TONE': 'dry'}


# =============================================================================
# f. ONE CONFIG VALUE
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
# g. THE PARAMETERS MAP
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
# h. THE SHAPE
# =============================================================================


@pytest.mark.asyncio
async def test_wiring_provider_source_and_avoid_mocks_each_move_the_engine_key(catalog, engines):
    """Each of these is another engine: what the engine builds, where work enters, which models it may call."""
    # The base spec, then one shape edit at a time
    base = _pipeline()
    rewired = copy.deepcopy(base)
    rewired['components'][1]['input'] = [{'lane': 'text', 'from': 'webhook_1'}]
    other_provider = copy.deepcopy(base)
    other_provider['components'][1]['provider'] = 'local_tool'
    other_source = copy.deepcopy(base)
    other_source['source'] = 'prompt_1'
    real_models = dict(copy.deepcopy(base), avoidMocks=True)

    # Every edit is an engine key of its own, apart from the base and from each other
    keys = [(await _keys(spec))[0] for spec in (base, rewired, other_provider, other_source, real_models)]
    assert len(set(keys)) == len(keys)


# =============================================================================
# i. KEY ORDER AND LIST ORDER INSIDE A CONFIG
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


# =============================================================================
# j. A TYPED ENV VALUE
# =============================================================================


@pytest.mark.asyncio
async def test_a_placeholder_on_an_integer_leaf_carries_its_typed_value(catalog, engines, merged_env):
    """
    ``"5"`` from the env on an integer leaf is carried as ``5``: equal typed values are one global key.

    The written-out ``5`` is another configuration identity (the resolved
    config keeps the placeholder), so it is another control; its resolved
    config with the env filled in and typed holds the same value, so it is
    the same global key and shares the IGlobal.
    """
    # The integer leaf as a placeholder under three spellings of five, then
    # written as a literal five, then a placeholder under six
    placeholder = _pipeline()
    placeholder['components'][1]['config'] = {'maxTokens': '${ROCKETRIDE_MAX}'}
    literal = _pipeline()
    literal['components'][1]['config'] = {'maxTokens': 5}

    fives = [await _control_with_env(merged_env, placeholder, {'ROCKETRIDE_MAX': text}) for text in ('5', '05', ' 5')]
    written = await _control_with_env(merged_env, literal, {})
    six = await _control_with_env(merged_env, placeholder, {'ROCKETRIDE_MAX': '6'})

    # The open carries an integer, whatever text the env held
    carried = fives[0].caller_config()[fives[0].index_map.to_index('prompt_1')]['maxTokens']
    assert carried == 5 and type(carried) is int

    # Equal typed values: one global key, one engine; another value: another key
    assert {control.global_key for control in fives} == {written.global_key}
    assert {control.task.engine_key for control in (*fives, written, six)} == {written.task.engine_key}
    assert six.global_key != written.global_key
    assert written.config_hash != fives[0].config_hash
