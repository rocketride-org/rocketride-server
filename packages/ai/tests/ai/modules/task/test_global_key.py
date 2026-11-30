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

"""The global key and the release of IGlobals (plan 4.1 rule 1).

Every control carries a GLOBAL KEY: the SHA-256 of the canonical JSON of its
resolved configuration with its env filled in (``resolved_caller_config()``),
so the controls of one resolved configuration share one IGlobal per node on an
engine, however their specs spell it, and a control of another configuration
(another value, another env value, another encrypted secret) gets its own. The key rides
every frame's ``_caller``. When a control ends, or its key changes, it drops its
reference; the server tells the engine ``release`` only when no other control
holding that engine still uses the key, and never an engine that is not
running (stopping, stopped, a dormant control's). The frame is the server's
own (``TaskEngine.release_globals``), sent in the background; a failure costs
only the engine's idle sweep.
"""

from __future__ import annotations

import asyncio
import hashlib
from typing import Any, List, Tuple
from unittest.mock import AsyncMock, MagicMock

import pytest
from rocketlib.config import ENGINE_OWNED_KEYS

from ai.common import node_config
from ai.constants import CONST_ENGINE_IDLE_TTL
from ai.modules.task import caller_stamp, deploy_events, task_engine
from ai.modules.task.task_control import DeploymentRef, global_key_of
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.types import EngineState, TaskError

from . import test_task_engine_sharing as sharing
from .test_task_engine_sharing import _account, _attach, _copy, _pipeline, _publish, _server, _start

# The sharing module's fixtures, under their own names
catalog = sharing.catalog
engines = sharing.engines
clock = sharing.clock
deployments = sharing.deployments
serving = sharing.serving

# =============================================================================
# HELPERS
# =============================================================================


@pytest.fixture
def released(monkeypatch) -> List[Tuple[TaskEngine, str]]:
    """Every ``release`` the server sends, as ``(engine, global key)``, in order."""
    sent: List[Tuple[TaskEngine, str]] = []

    async def release(self, global_key):
        sent.append((self, global_key))
        return True

    monkeypatch.setattr(TaskEngine, 'release_globals', release)
    return sent


async def _drain(ts) -> None:
    """Let every release the server put in the background reach its engine."""
    while ts._release_tasks:
        await asyncio.gather(*list(ts._release_tasks))


def _other(project_id='docBrainOther'):
    """The same shape (the same engine) with another configuration: another global key."""
    return _pipeline(project_id=project_id, instructions=['Be brief.'])


# =============================================================================
# THE KEY
# =============================================================================


def test_the_key_is_the_sha256_of_the_canonical_bytes_of_the_resolved_config():
    """Sorted keys at every depth, no whitespace, ASCII escapes: nothing depends on the process."""
    config = [{'b': [True, None, 1.5], 'a': 'café'}, {}]
    expected = hashlib.sha256(b'[{"a":"caf\\u00e9","b":[true,null,1.5]},{}]').hexdigest()

    # The literal bytes: no dict order, no id(), no repr of an object
    assert global_key_of(config) == expected
    # The same values inserted in another order are the same key
    assert global_key_of([{'a': 'café', 'b': [True, None, 1.5]}, {}]) == expected
    # Any value apart is another key; so is a stack index apart
    assert global_key_of([{'a': 'cafe', 'b': [True, None, 1.5]}, {}]) != expected
    assert global_key_of([{}, {'a': 'café', 'b': [True, None, 1.5]}]) != expected


@pytest.mark.asyncio
async def test_two_controls_of_one_resolved_configuration_share_one_key(catalog, engines):
    """Two projects of one shape and one configuration: two controls, one engine, one key."""
    ts = _server()
    a = await _start(ts, _pipeline())
    b = await _start(ts, _copy())
    other = await _start(ts, _other())

    assert a is not b and a.task is b.task is other.task
    assert a.global_key == b.global_key == global_key_of(a.resolved_caller_config())
    assert len(a.global_key) == 64 and set(a.global_key) <= set('0123456789abcdef')
    # Another configuration on the same engine is another key
    assert other.global_key != a.global_key


@pytest.mark.asyncio
async def test_the_key_hashes_each_nodes_resolved_values_and_its_encrypted_section(catalog, engines, monkeypatch):
    """
    The bytes are the resolved config by stack index: defaults in, env filled, ``secureParameters`` as stored.

    The resolver skips a stored ``secureParameters`` block, yet the engine
    decrypts it into the node's values: two specs apart only there are two
    keys, never one IGlobal holding the first caller's secret.
    """
    # The small catalog's resolver, skipping the encrypted section at the
    # config root as the engine's resolver does
    resolve = node_config.resolve_node_config

    def skipping(provider, config):
        """Resolve ``config`` without the sections the engine owns."""
        # The engine-owned keys never reach the resolved view
        return resolve(provider, {key: value for key, value in config.items() if key not in ENGINE_OWNED_KEYS})

    monkeypatch.setattr(node_config, 'resolve_node_config', skipping)

    # The resolved view of the plain spec: every default of every node, by stack index
    ts = _server()
    plain = await _start(ts, _pipeline())
    prompt = plain.index_map.to_index('prompt_1')
    webhook = plain.index_map.to_index('webhook_1')
    expected = [None, None]
    expected[prompt] = dict(sharing.DEFAULTS['prompt'])
    expected[webhook] = dict(sharing.DEFAULTS['webhook'])
    assert plain.resolved_caller_config() == expected
    assert plain.global_key == global_key_of(expected)

    # Two specs whose only difference is an encrypted section: two keys
    secured = []
    for token in ('sealed-a', 'sealed-b'):
        spec = _pipeline(project_id=f'secured-{token}')
        spec['components'][1]['config'] = {'secureParameters': {'token': token, 'secure': ['apikey']}}
        secured.append(await _start(ts, spec))
    first, second = secured
    assert first.resolved_caller_config()[prompt]['secureParameters'] == {'token': 'sealed-a', 'secure': ['apikey']}
    assert len({first.global_key, second.global_key, plain.global_key}) == 3


def _sealed(token: str):
    """The plain pipeline whose prompt carries one encrypted section sealed with ``token``."""
    # The prompt's whole stored config is the encrypted section
    spec = _pipeline()
    spec['components'][1]['config'] = {'secureParameters': {'token': token, 'secure': ['apikey']}}
    return spec


@pytest.mark.asyncio
async def test_two_specs_apart_only_in_an_encrypted_secret_are_two_controls(catalog, engines, monkeypatch):
    """
    The control match hashes the stored ``secureParameters`` block beside the resolved values, as the global key does.

    Both resolvers here skip the block, as the engine's does, so without it
    the two specs resolve alike and the second submission would be served
    by the first one's control, with the first one's secret.
    """
    # Step 1: the key resolver and the control's own resolver both skip the
    # engine-owned section at the config root
    resolve = node_config.resolve_node_config

    def skipping(provider, config):
        """Resolve ``config`` without the sections the engine owns."""
        # The engine-owned keys never reach the resolved view
        return resolve(provider, {key: value for key, value in config.items() if key not in ENGINE_OWNED_KEYS})

    monkeypatch.setattr(node_config, 'resolve_node_config', skipping)
    monkeypatch.setattr(task_engine, 'resolve_node_config', skipping)

    # Step 2: the same spec twice, then one sealed with another secret
    ts = _server()
    first = await _start(ts, _sealed('sealed-a'))
    again = await _start(ts, _sealed('sealed-a'))
    other = await _start(ts, _sealed('sealed-b'))

    # The same secret is the same control; another secret is a second control beside it, on the same engine
    assert again is first
    assert other is not first and other.task is first.task
    assert other.config_hash != first.config_hash and other.global_key != first.global_key
    assert set(ts._task_control) == {first.key, other.key}


@pytest.mark.asyncio
async def test_a_different_env_value_is_a_different_key(catalog, engines, deployments, monkeypatch):
    """One spec, one config hash, two team contexts: the opens carry two values, so two keys."""

    async def merged(user_id, org_id, team_id):
        return {'ROCKETRIDE_TONE': f'tone-of-{team_id}'}

    monkeypatch.setattr(deployments, 'get_merged_env', merged)
    ts = _server()
    a = await _start(ts, _pipeline(instructions=['${ROCKETRIDE_TONE}']), user='user-a', team='team-1')
    b = await _start(
        ts, _pipeline(project_id='other', instructions=['${ROCKETRIDE_TONE}']), user='user-a', team='team-2'
    )
    same = await _start(
        ts, _pipeline(project_id='third', instructions=['${ROCKETRIDE_TONE}']), user='user-a', team='team-1'
    )

    assert a.task is b.task and a.config_hash == b.config_hash
    assert a.global_key != b.global_key
    # The same env value is the same key
    assert same.global_key == a.global_key


@pytest.mark.asyncio
async def test_the_key_is_recomputed_when_the_env_changes(catalog, engines, deployments, monkeypatch):
    """``refresh_global_key`` is the one place a new env or config becomes a new key."""

    async def merged(user_id, org_id, team_id):
        return {'ROCKETRIDE_TONE': 'dry'}

    monkeypatch.setattr(deployments, 'get_merged_env', merged)
    ts = _server()
    control = await _start(ts, _pipeline(instructions=['${ROCKETRIDE_TONE}']))
    before = control.global_key

    control.env = {'ROCKETRIDE_TONE': 'warm'}
    assert control.refresh_global_key() == control.global_key != before

    control.env = {'ROCKETRIDE_TONE': 'dry'}
    assert control.refresh_global_key() == before


@pytest.mark.asyncio
async def test_the_key_rides_every_frame_of_the_control(catalog, engines):
    """``_caller.globalKey`` on the open and on every later frame, beside the control id."""
    ts = _server()
    control = await _start(ts, _pipeline())

    for subcommand in ('open', 'write', 'close', 'cancel', 'tool'):
        stamp = caller_stamp.mint(sharing._caller(), control, correlation_id='r', subcommand=subcommand, pipe_id=1)
        assert (stamp['globalKey'], stamp['controlId']) == (control.global_key, control.control_id)


# =============================================================================
# THE SERVER RELEASES A KEY ONLY WHEN ITS LAST CONTROL ON THE ENGINE ENDS
# =============================================================================


@pytest.mark.asyncio
async def test_ending_one_of_two_controls_sharing_a_key_sends_no_release_and_the_last_one_does(
    catalog, engines, released
):
    """Stop is a release of a reference: the key goes from the engine with its last control there."""
    ts = _server()
    a = await _start(ts, _pipeline())
    b = await _start(ts, _copy())
    other = await _start(ts, _other())
    engine = a.task

    # The first of two sharing controls goes: the other still runs on the key
    await ts.stop_task(a.key)
    await _drain(ts)
    assert released == []

    # The last control on the key goes while the engine runs on for another key
    await ts.stop_task(b.key)
    await _drain(ts)
    assert released == [(engine, a.global_key)]

    # The engine's last hold stops it: nothing is sent to a stopping engine
    await ts.stop_task(other.key)
    await _drain(ts)
    assert released == [(engine, a.global_key)]
    assert engines == [(engine, 'user')]


@pytest.mark.asyncio
async def test_a_ttl_expiry_releases_the_key_on_an_engine_that_runs_on(catalog, engines, clock, released):
    """A control's own ttl ends it; its key goes from the engine its other holder keeps."""
    ts = _server()
    short = await _start(ts, _pipeline(), ttl=60)
    patient = await _start(ts, _other(), ttl=600)
    engine = short.task

    clock.advance(60)
    await ts._ttl_cycle()
    await _drain(ts)

    assert short.key not in ts._task_control and ts._task_control[patient.key] is patient
    assert released == [(engine, short.global_key)]


@pytest.mark.asyncio
async def test_a_restart_in_place_releases_the_old_key_once_the_control_runs_on_the_new_one(
    catalog, engines, monkeypatch
):
    """The same control keeps the engine: an unchanged key stays, a changed one goes once the control carries the new one."""
    ts = _server()
    dev = await _start(ts, _pipeline())
    engine, first_key = dev.task, dev.global_key
    seen: List[Tuple[str, Any]] = []

    async def release(self, global_key):
        """Record the released key beside the key the control carries when the frame goes."""
        # What the control runs on when the frame goes: already the new key
        seen.append((global_key, dev.global_key))
        return True

    monkeypatch.setattr(TaskEngine, 'release_globals', release)
    conn = MagicMock()
    conn._account_info = _account('user-a')

    # The same configuration again: the same control on the same key, nothing released
    same = await ts.restart_task({'arguments': {'token': dev.control_id, 'pipeline': _pipeline()}}, conn=conn)
    await _drain(ts)
    assert same['token'] == dev.control_id and dev.global_key == first_key and seen == []

    # Another configuration: the old key goes from the engine the control keeps
    changed = await ts.restart_task(
        {'arguments': {'token': dev.control_id, 'pipeline': _pipeline(instructions='second draft')}}, conn=conn
    )
    await _drain(ts)
    assert changed['token'] == dev.control_id and dev.task is engine and dev.global_key != first_key
    assert seen == [(first_key, dev.global_key)]


@pytest.mark.asyncio
async def test_unpublishing_releases_the_key_of_the_controls_it_removes(catalog, engines, released):
    """The kill switch removes the deployment's controls; their key goes from the engine another caller keeps."""
    ts = _server()
    deployed = await _publish(ts, _pipeline(), user='user-a', rung='me')
    other = await _publish(ts, _pipeline(instructions=['Be brief.']), user='user-b', rung='me')
    assert other.task is deployed.task and other.global_key != deployed.global_key

    await deploy_events.release_deployment_holds(ts, 'org-1', '=user/user-a', 'docBrain', 'disabled')
    await _drain(ts)

    assert deployed.key not in ts._task_control
    assert released == [(other.task, deployed.global_key)]


@pytest.mark.asyncio
async def test_a_control_the_kill_switch_catches_on_its_next_request_lets_its_engine_go(
    catalog, engines, monkeypatch, released
):
    """A hold the release pass could not drop is dropped on its next request by the hold rule: its engine was its alone, so it stops."""
    ts = _server()
    deployment = DeploymentRef(org_id='org-1', team_id='=user/user-a', project_id='docBrain')
    first = await _start(ts, _pipeline(), run_kind='deploy', owner_kind='user', deployment=deployment)
    assert await _attach(ts, first.address, _account('user-a'), 'task.data') is first
    await asyncio.sleep(0.05)  # the disable comes later than the registrations

    async def failing_remove(key, **kwargs):
        raise RuntimeError('store hiccup')

    monkeypatch.setattr(ts, 'remove_task', failing_remove)
    with pytest.raises(RuntimeError, match='1 hold'):
        await ts.release_deployment_holds(deployment)
    await _drain(ts)
    assert released == []

    # The next request is refused and the control dropped: the engine it held
    # last stops, which ends every IGlobal there, so no release is sent
    engine = first.task
    with pytest.raises(TaskError):
        await _attach(ts, first.address, _account('user-a'), 'task.data')
    await _drain(ts)
    assert first.key not in ts._task_control
    assert engines == [(engine, 'unpublished')] and released == []


@pytest.mark.asyncio
async def test_a_control_the_kill_switch_catches_releases_its_key_on_an_engine_another_control_keeps(
    catalog, engines, monkeypatch, released
):
    """The engine runs on for its other holder: the caught control's key is released there."""
    ts = _server()
    deployment = DeploymentRef(org_id='org-1', team_id='=user/user-a', project_id='docBrain')
    first = await _start(ts, _pipeline(), run_kind='deploy', owner_kind='user', deployment=deployment)
    keeper = await _start(ts, _other(), run_kind='deploy', owner_kind='user')
    assert keeper.task is first.task and keeper.global_key != first.global_key
    await asyncio.sleep(0.05)  # the disable comes later than the registrations

    async def failing_remove(key, **kwargs):
        raise RuntimeError('store hiccup')

    monkeypatch.setattr(ts, 'remove_task', failing_remove)
    with pytest.raises(RuntimeError, match='1 hold'):
        await ts.release_deployment_holds(deployment)

    # The caught control goes on its next request; its key goes from the engine the keeper holds
    engine = first.task
    with pytest.raises(TaskError):
        await _attach(ts, first.address, _account('user-a'), 'task.data')
    await _drain(ts)
    assert first.key not in ts._task_control and engines == []
    assert engine.holds == {keeper.key} and released == [(engine, first.global_key)]


@pytest.mark.asyncio
async def test_a_failed_start_releases_the_key_on_an_engine_another_control_keeps(
    catalog, engines, monkeypatch, released
):
    """A control registered on a running engine and then failed goes; its key goes with it, the engine stays."""
    ts = _server()
    keeper = await _start(ts, _pipeline())
    engine = keeper.task
    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock(side_effect=TimeoutError('silent')))

    with pytest.raises(TaskError):
        await ts.start_task(
            {'command': 'execute', 'arguments': {'pipeline': _other()}},
            MagicMock(),
            client_id='user-a',
            user_id='user-a',
            team_id='team-1',
            org_id='org-1',
            developer_id='acme',
            wait_for_running=True,
        )
    await _drain(ts)

    assert list(ts._task_control) == [keeper.key] and engine.holds == {keeper.key}
    assert len(released) == 1 and released[0][0] is engine and released[0][1] != keeper.global_key


@pytest.mark.asyncio
async def test_a_dormant_controls_end_sends_nothing(catalog, engines, clock, released):
    """An engine stopped on its inactivity timer ended every IGlobal itself: its controls' ends send nothing."""
    ts = _server()
    a = await _start(ts, _pipeline(), ttl=24 * 3600)
    b = await _start(ts, _other(), ttl=24 * 3600)
    clock.advance(CONST_ENGINE_IDLE_TTL)
    await ts._ttl_cycle()
    assert a.dormant and b.dormant

    await ts.stop_task(a.key)
    await _drain(ts)

    assert a.key not in ts._task_control
    assert released == []


@pytest.mark.asyncio
async def test_a_changed_key_releases_the_old_one_only_when_no_other_holder_uses_it(catalog, engines, released):
    """The environment-swap seam: the control's old key is dropped like an ending control's."""
    ts = _server()
    a = await _start(ts, _pipeline())
    b = await _start(ts, _copy())
    other = await _start(ts, _other())
    engine = a.task
    shared = a.global_key

    # An unchanged key keeps its IGlobals
    ts.global_key_changed(a, shared)
    await _drain(ts)
    assert released == []

    # a moves off the shared key; b still runs on it
    a.global_key = 'a' * 64
    ts.global_key_changed(a, shared)
    await _drain(ts)
    assert released == []

    # b moves off it too: nobody on the engine uses it now
    b.global_key = 'b' * 64
    ts.global_key_changed(b, shared)
    await _drain(ts)
    assert released == [(engine, shared)]
    assert other.task is engine


# =============================================================================
# THE FRAME
# =============================================================================


@pytest.mark.asyncio
async def test_release_globals_sends_the_servers_own_frame_to_a_running_engine(catalog, engines, monkeypatch):
    """The frame names the key and nothing else, on the engine's data channel."""
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    send = AsyncMock(return_value={'body': {'released': True}})
    monkeypatch.setattr(TaskEngine, '_send_data', send)

    assert await engine.release_globals(control.global_key) is True
    send.assert_awaited_once_with(
        {'command': 'rrext_process', 'arguments': {'subcommand': 'release', 'globalKey': control.global_key}}
    )


@pytest.mark.asyncio
async def test_release_globals_sends_nothing_without_a_key_or_to_an_engine_not_running(catalog, engines, monkeypatch):
    """The default slot is never released, and a stopping engine ends every IGlobal itself."""
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    send = AsyncMock()
    monkeypatch.setattr(TaskEngine, '_send_data', send)

    assert await engine.release_globals('') is False
    engine.state = EngineState.STOPPING
    assert await engine.release_globals(control.global_key) is False
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_release_that_fails_is_logged_and_never_raised(catalog, engines, monkeypatch):
    """Best effort: the stop goes on, and the engine's idle sweep ends the IGlobal instead."""
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    monkeypatch.setattr(TaskEngine, '_send_data', AsyncMock(side_effect=ConnectionError('gone')))
    engine.debug_message = MagicMock()

    assert await engine.release_globals(control.global_key) is False
    assert 'gone' in engine.debug_message.call_args[0][0]


@pytest.mark.asyncio
async def test_a_stop_never_waits_on_a_release_that_hangs(catalog, engines, monkeypatch):
    """The frame goes in the background: a stop returns while it is still on its way."""
    ts = _server()
    a = await _start(ts, _pipeline())
    await _start(ts, _other())
    gate = asyncio.Event()

    async def hang(self, global_key):
        await gate.wait()
        return True

    monkeypatch.setattr(TaskEngine, 'release_globals', hang)
    await asyncio.wait_for(ts.stop_task(a.key), timeout=5)

    assert a.key not in ts._task_control and len(ts._release_tasks) == 1
    gate.set()
    await _drain(ts)
    assert ts._release_tasks == set()
