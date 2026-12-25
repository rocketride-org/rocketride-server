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
resolved configuration as written (``resolved_caller_config()``), so two
controls of one resolved configuration carry the same one however their specs
spell it and whoever runs them, and a control of another configuration carries
its own.

It is no longer what an IGlobal is SHARED by. The engine keys an IGlobal by
control, org, user and this key, so one caller's IGlobal is never another's
and two controls never share one however alike their configuration. What the
key does here is say which CONFIGURATION a binding's IGlobal was built from -
which is why it rides every frame's ``_caller``, and why a frame carrying a
changed one gets a slot of its own rather than an older caller's.

When a control ends, or its configuration changes, the server tells the engine
``release`` for THAT CONTROL, which ends every caller's IGlobal of it: there is
no reference to count, since a control's slots are nobody else's. Nothing is
sent to an engine that is not running (stopping, stopped, a dormant
control's). The frame is the server's own (``TaskEngine.release_globals``),
sent in the background; a failure costs only the engine's idle sweep.
"""

from __future__ import annotations

import asyncio
import hashlib
from typing import Any, List, Tuple
from unittest.mock import AsyncMock, MagicMock

import pytest
from rocketlib.config import LEGACY_ENGINE_KEYS

from ai.common import node_config
from ai.constants import CONST_ENGINE_IDLE_TTL
from ai.credentials.keyring import AccountRef
from ai.modules.task import caller_stamp, deploy_events, task_engine
from ai.modules.task.task_control import DeploymentRef, global_key_of
from ai.modules.task.task_credentials import NodeCredential, NodeScopes, with_connection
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
members = sharing.members

# =============================================================================
# HELPERS
# =============================================================================


class _Released(list):
    """Every ``release`` the server sends, as ``(engine, control key)``, and beside them the fingerprint each named."""

    def __init__(self) -> None:
        super().__init__()
        #: The ``global_key`` each release named, in order (None: every configuration of the control)
        self.keys: List[Any] = []


@pytest.fixture
def released(monkeypatch) -> List[Tuple[TaskEngine, str]]:
    """Every ``release`` the server sends, as ``(engine, control key)``, in order; ``.keys`` the fingerprints named."""
    sent = _Released()

    async def release(self, control_id, global_key=None):
        sent.append((self, control_id))
        sent.keys.append(global_key)
        return True

    monkeypatch.setattr(TaskEngine, 'release_globals', release)
    return sent


async def _drain(ts) -> None:
    """Let every release the server put in the background reach its engine."""
    while ts._release_tasks:
        await asyncio.gather(*list(ts._release_tasks))
        # A finished task leaves the set by its done callback: one turn of the loop runs it
        await asyncio.sleep(0)


def _other(project_id='docBrainOther'):
    """The same shape (the same engine) with another configuration: another fingerprint."""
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
async def test_two_controls_of_one_resolved_configuration_have_the_same_fingerprint(catalog, engines):
    """Two projects of one shape and configuration have one fingerprint - and still never share an IGlobal.

    The engine keys IGlobals by CONTROL AND CALLER, so this key is no longer
    what any IGlobal is shared by: what it is for is noticing that a
    control's configuration changed. Two controls alike in every value have
    the same fingerprint and an IGlobal each, which is the engine's own case
    (store::controls, "two controls NEVER share an IGlobal").
    """
    ts = _server()
    a = await _start(ts, _pipeline())
    b = await _start(ts, _copy())
    other = await _start(ts, _other())

    assert a is not b and a.task is b.task is other.task
    assert a.global_key == b.global_key == global_key_of(a.resolved_caller_config())
    assert len(a.global_key) == 64 and set(a.global_key) <= set('0123456789abcdef')
    # Another configuration on the same engine has another fingerprint
    assert other.global_key != a.global_key


@pytest.mark.asyncio
async def test_the_key_hashes_each_nodes_resolved_values_and_nothing_the_resolver_skips(catalog, engines, monkeypatch):
    """
    The bytes are the resolved config by stack index: defaults in, a skipped key nowhere.

    The resolver skips a stale ``secureParameters`` block a saved pipeline
    may still carry (``LEGACY_ENGINE_KEYS``), and nothing puts it back: specs
    apart only in such a block hash to one key.
    """
    # The small catalog's resolver, skipping the engine-owned keys at the
    # config root as the engine's resolver does
    resolve = node_config.resolve_node_config

    def skipping(provider, config):
        """Resolve ``config`` without the engine-owned keys."""
        return resolve(provider, {key: value for key, value in config.items() if key not in LEGACY_ENGINE_KEYS})

    monkeypatch.setattr(node_config, 'resolve_node_config', skipping)

    # The resolved view of the plain spec: every default of every node, by stack index
    ts = _server()
    plain = await _start(ts, _pipeline())
    prompt = plain.index_map.to_index('prompt_1')
    webhook = plain.index_map.to_index('webhook_1')
    expected = [None, None]
    expected[prompt] = dict(sharing.DEFAULTS['rocketride.prompt'])
    expected[webhook] = dict(sharing.DEFAULTS['rocketride.webhook'])
    assert plain.resolved_caller_config() == expected
    assert plain.global_key == global_key_of(expected)

    # Two specs whose only difference is a stale block: the plain spec's key
    stale = []
    for token in ('sealed-a', 'sealed-b'):
        spec = _pipeline(project_id=f'stale-{token}')
        spec['components'][1]['config'] = {'secureParameters': {'token': token, 'secure': ['apikey']}}
        stale.append(await _start(ts, spec))
    first, second = stale
    assert first.resolved_caller_config() == expected
    assert first.global_key == second.global_key == plain.global_key


def _stale(token: str):
    """The plain pipeline whose prompt carries one stale ``secureParameters`` block holding ``token``."""
    # The prompt's whole stored config is the stale block
    spec = _pipeline()
    spec['components'][1]['config'] = {'secureParameters': {'token': token, 'secure': ['apikey']}}
    return spec


@pytest.mark.asyncio
async def test_two_specs_apart_only_in_a_stale_block_are_one_control(catalog, engines, monkeypatch):
    """
    The control match hashes the resolved values only, as the global key does.

    Both resolvers here skip a stale ``secureParameters`` block, as the
    engine's does: the node never sees it, so it is no other configuration.
    """
    # Step 1: the key resolver and the control's own resolver both skip the
    # engine-owned keys at the config root
    resolve = node_config.resolve_node_config

    def skipping(provider, config):
        """Resolve ``config`` without the engine-owned keys."""
        return resolve(provider, {key: value for key, value in config.items() if key not in LEGACY_ENGINE_KEYS})

    monkeypatch.setattr(node_config, 'resolve_node_config', skipping)
    monkeypatch.setattr(task_engine, 'resolve_node_config', skipping)

    # Step 2: the same spec twice, then one whose stale block holds another token
    ts = _server()
    first = await _start(ts, _stale('sealed-a'))
    again = await _start(ts, _stale('sealed-a'))
    other = await _start(ts, _stale('sealed-b'))

    # All three are the one control
    assert again is first and other is first
    assert set(ts._task_control) == {first.key}


@pytest.mark.asyncio
async def test_the_key_is_the_same_in_every_team_context_and_with_any_env_sent(catalog, engines):
    """One spec in two team contexts, and once with an ``env`` sent: the config as written is one key."""
    ts = _server()
    a = await _start(ts, _pipeline(instructions=['Be brief.']), user='user-a', team='team-1')
    b = await _start(ts, _pipeline(project_id='other', instructions=['Be brief.']), user='user-a', team='team-2')
    sent = await _start(
        ts, _pipeline(project_id='third', instructions=['Be brief.']), user='user-a', env={'ROCKETRIDE_TONE': 'warm'}
    )

    assert a.task is b.task and a.config_hash == b.config_hash
    assert a.global_key == b.global_key == sent.global_key
    # Another written value is another key
    other = await _start(ts, _pipeline(project_id='fourth', instructions=['Be thorough.']), user='user-a')
    assert other.global_key != a.global_key


@pytest.mark.asyncio
async def test_the_key_is_recomputed_when_the_config_changes(catalog, engines):
    """``refresh_global_key`` is the one place a new config becomes a new key."""
    ts = _server()
    control = await _start(ts, _pipeline(instructions=['Be brief.']))
    before = control.global_key
    prompt = control.index_map.to_index('prompt_1')

    control.config[prompt] = {'instructions': ['Be thorough.']}
    assert control.refresh_global_key() == control.global_key != before

    control.config[prompt] = {'instructions': ['Be brief.']}
    assert control.refresh_global_key() == before


@pytest.mark.asyncio
async def test_every_part_of_the_slot_key_rides_every_frame(catalog, engines):
    """The engine keys an IGlobal by control, org, user and fingerprint, so a frame carries all four.

    The fingerprint is no longer a set of IGlobals shared by several
    controls: it says which CONFIGURATION this binding's IGlobal was built
    from, which is why a frame carrying a changed one gets a slot of its own
    rather than an older caller's.
    """
    ts = _server()
    control = await _start(ts, _pipeline())

    for subcommand in ('open', 'write', 'close', 'cancel', 'tool'):
        stamp = caller_stamp.mint(sharing._caller(), control, correlation_id='r', subcommand=subcommand, pipe_id=1)
        assert stamp['controlId'] == control.control_id
        assert stamp['globalKey'] == control.global_key
        # The caller inside the control: what makes the IGlobal theirs
        assert 'userId' in stamp and 'orgId' in stamp


# =============================================================================
# THE SERVER RELEASES A KEY ONLY WHEN ITS LAST CONTROL ON THE ENGINE ENDS
# =============================================================================


@pytest.mark.asyncio
async def test_each_control_releases_its_own_iglobals_when_it_ends(catalog, engines, released):
    """There is no reference to count any more: a control's slots are nobody else's.

    Two controls of one configuration used to share one IGlobal, so a stop
    released nothing until the last of them went. Keyed by control, each
    control's slots are its own and go when it does - including the slots of
    every caller that ran through it.
    """
    ts = _server()
    a = await _start(ts, _pipeline())
    b = await _start(ts, _copy())
    other = await _start(ts, _other())
    engine = a.task

    # The first control goes, and its own IGlobals go with it at once
    await ts.stop_task(a.key)
    await _drain(ts)
    assert released == [(engine, a.key)]

    # The second's are its own too
    await ts.stop_task(b.key)
    await _drain(ts)
    assert released == [(engine, a.key), (engine, b.key)]

    # The engine's last hold stops it: nothing is sent to a stopping engine
    await ts.stop_task(other.key)
    await _drain(ts)
    assert released == [(engine, a.key), (engine, b.key)]
    assert engines == [(engine, 'user')]


@pytest.mark.asyncio
async def test_a_ttl_expiry_releases_the_controls_iglobals_on_an_engine_that_runs_on(catalog, engines, clock, released):
    """A control's own ttl ends it; its IGlobals go from the engine its other holder keeps."""
    ts = _server()
    short = await _start(ts, _pipeline(), ttl=60)
    patient = await _start(ts, _other(), ttl=600)
    engine = short.task

    clock.advance(60)
    await ts._ttl_cycle()
    await asyncio.wait_for(asyncio.gather(*ts._ttl_stops), 5)
    await _drain(ts)

    assert short.key not in ts._task_control and ts._task_control[patient.key] is patient
    assert released == [(engine, short.key)]


@pytest.mark.asyncio
async def test_a_restart_in_place_releases_the_controls_iglobals_only_when_its_configuration_changed(
    catalog, engines, monkeypatch
):
    """The seam that matters most: keyed by control, a slot SURVIVES a configuration change unless released.

    An unchanged restart keeps the IGlobals, as it always did. A changed one
    releases them, and that is now the only thing standing between a caller
    and a client - or a credential - built from a configuration that is gone.
    The frame names the configuration it retires, the control's old key,
    never the key the control runs on now, so the engine ends what was built
    from the old configuration and keeps a slot already built from the new
    one.
    """
    ts = _server()
    dev = await _start(ts, _pipeline())
    engine, first_key = dev.task, dev.global_key
    seen: List[Tuple[str, Any]] = []

    async def release(self, control_id, global_key=None):
        """Record the released control beside the fingerprint the frame names."""
        seen.append((control_id, global_key))
        return True

    monkeypatch.setattr(TaskEngine, 'release_globals', release)
    conn = MagicMock()
    conn._account_info = _account('user-a')

    # The same configuration again: the same control, the same fingerprint,
    # and its callers keep the IGlobals they are using
    same = await ts.restart_task({'arguments': {'token': dev.control_id, 'pipeline': _pipeline()}}, conn=conn)
    await _drain(ts)
    assert same['token'] == dev.control_id and dev.global_key == first_key and seen == []

    # Another configuration: the slots built from the old one go from the
    # engine the control keeps, and nothing names the key the control runs on now
    changed = await ts.restart_task(
        {'arguments': {'token': dev.control_id, 'pipeline': _pipeline(instructions='second draft')}}, conn=conn
    )
    await _drain(ts)
    assert changed['token'] == dev.control_id and dev.task is engine and dev.global_key != first_key
    assert seen == [(dev.key, first_key)]
    assert all(key != dev.global_key for _, key in seen)


@pytest.mark.asyncio
async def test_unpublishing_releases_the_iglobals_of_the_controls_it_removes(catalog, engines, released):
    """The kill switch removes the deployment's controls; their IGlobals go from the engine another caller keeps."""
    ts = _server()
    deployed = await _publish(ts, _pipeline(), user='user-a', rung='me')
    other = await _publish(ts, _pipeline(instructions=['Be brief.']), user='user-b', rung='me')
    assert other.task is deployed.task and other.global_key != deployed.global_key

    await deploy_events.release_deployment_holds(ts, 'org-1', '=user/user-a', 'docBrain', 'disabled')
    await _drain(ts)

    assert deployed.key not in ts._task_control
    assert released == [(other.task, deployed.key)]


@pytest.mark.asyncio
async def test_a_control_the_kill_switch_catches_on_its_next_request_lets_its_engine_go(
    catalog, engines, members, monkeypatch, released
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
async def test_a_control_the_kill_switch_catches_releases_its_iglobals_on_an_engine_another_control_keeps(
    catalog, engines, members, monkeypatch, released
):
    """The engine runs on for its other holder: the caught control's IGlobals are released there."""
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

    # The caught control goes on its next request; its IGlobals go from the
    # engine the keeper holds
    engine = first.task
    with pytest.raises(TaskError):
        await _attach(ts, first.address, _account('user-a'), 'task.data')
    await _drain(ts)
    assert first.key not in ts._task_control and engines == []
    assert engine.holds == {keeper.key} and released == [(engine, first.key)]


@pytest.mark.asyncio
async def test_a_failed_start_releases_its_iglobals_on_an_engine_another_control_keeps(
    catalog, engines, monkeypatch, released
):
    """A control registered on a running engine and then failed goes; its IGlobals go with it, the engine stays."""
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
    assert len(released) == 1 and released[0][0] is engine and released[0][1] != keeper.key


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
async def test_a_changed_configuration_releases_that_controls_iglobals_and_no_others(catalog, engines, released):
    """The configuration-change seam: each control's own, as soon as its configuration changes."""
    ts = _server()
    a = await _start(ts, _pipeline())
    b = await _start(ts, _copy())
    other = await _start(ts, _other())
    engine = a.task
    shared = a.global_key

    # An unchanged configuration keeps its IGlobals
    ts.global_key_changed(a, shared)
    await _drain(ts)
    assert released == []

    # a's configuration changed: ITS callers' IGlobals go, and only its own -
    # b ran on the same values but has slots of its own
    a.global_key = 'a' * 64
    ts.global_key_changed(a, shared)
    await _drain(ts)
    assert released == [(engine, a.key)]

    # b's change releases b's
    b.global_key = 'b' * 64
    ts.global_key_changed(b, shared)
    await _drain(ts)
    assert released == [(engine, a.key), (engine, b.key)]
    assert other.task is engine
    # Each release names the configuration it retires (the old fingerprint), so the engine ends
    # only the slots built from it: slots already built from the new configuration stay
    assert released.keys == [shared, shared]


@pytest.mark.asyncio
async def test_a_control_that_ends_releases_every_configuration_of_it(catalog, engines, released):
    """A release naming no fingerprint: the control is gone, so every slot of it goes, whatever it was built from."""
    ts = _server()
    a = await _start(ts, _pipeline())
    engine = a.task

    ts._unregister_control(a)
    await _drain(ts)

    assert released == [(engine, a.key)]
    assert released.keys == [None]


# =============================================================================
# THE FRAME
# =============================================================================


@pytest.mark.asyncio
async def test_release_globals_sends_the_servers_own_frame_to_a_running_engine(catalog, engines, monkeypatch):
    """The frame names the control and nothing else, on the engine's data channel."""
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    send = AsyncMock(return_value={'body': {'released': True}})
    monkeypatch.setattr(TaskEngine, '_send_data', send)

    assert await engine.release_globals(control.key) is True
    send.assert_awaited_once_with(
        {'command': 'rrext_process', 'arguments': {'subcommand': 'release', 'controlId': control.key}}
    )

    # Naming a configuration: the frame carries it as globalKey, the name and value every frame's
    # _caller carries, so the engine retires only the slots built from that configuration
    send.reset_mock()
    assert await engine.release_globals(control.key, 'f' * 64) is True
    send.assert_awaited_once_with(
        {
            'command': 'rrext_process',
            'arguments': {'subcommand': 'release', 'controlId': control.key, 'globalKey': 'f' * 64},
        }
    )


@pytest.mark.asyncio
async def test_release_globals_sends_nothing_without_a_control_or_to_an_engine_not_running(
    catalog, engines, monkeypatch
):
    """The default slot is never released, and a stopping engine ends every IGlobal itself."""
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    send = AsyncMock()
    monkeypatch.setattr(TaskEngine, '_send_data', send)

    assert await engine.release_globals('') is False
    engine.state = EngineState.STOPPING
    assert await engine.release_globals(control.key) is False
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_release_that_fails_is_logged_and_never_raised(catalog, engines, monkeypatch):
    """Best effort: the stop goes on, and the engine's idle sweep ends the IGlobal instead."""
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    monkeypatch.setattr(TaskEngine, '_send_data', AsyncMock(side_effect=ConnectionError('gone')))
    engine.debug_message = MagicMock()

    assert await engine.release_globals(control.key) is False
    assert 'gone' in engine.debug_message.call_args[0][0]


@pytest.mark.asyncio
async def test_a_stop_never_waits_on_a_release_that_hangs(catalog, engines, monkeypatch):
    """The frame goes in the background: a stop returns while it is still on its way."""
    ts = _server()
    a = await _start(ts, _pipeline())
    await _start(ts, _other())
    gate = asyncio.Event()

    async def hang(self, control_id, global_key=None):
        await gate.wait()
        return True

    monkeypatch.setattr(TaskEngine, 'release_globals', hang)
    await asyncio.wait_for(ts.stop_task(a.key), timeout=5)

    assert a.key not in ts._task_control and len(ts._release_tasks) == 1
    gate.set()
    await _drain(ts)
    assert ts._release_tasks == set()


# =============================================================================
# A CONNECTION'S WRITE REACHES THE LIVE CONTROLS ON IT
# =============================================================================

#: The connection id of each row the tests' controls run on.
CONNECTIONS = {'row-1': 'c' * 32, 'row-2': 'd' * 32}

#: Every way a control's work can hold its old IGlobal while the connection changes.
HOLDS = ['request', 'binding', 'pipe', 'self-driven']


def _row(row_id: str = 'row-1', revision: str = '1') -> AccountRef:
    """A keyring row at ``revision`` (empty: a keyring that keeps none), as a start resolves it."""
    return AccountRef(row_id, 'user', 'qdrant', row_id, '', {}, {'collection': ['docs']}, revision=revision)


def _on_row(control, row_id: str = 'row-1', revision: str = '1') -> None:
    """Resolve ``control``'s prompt onto ``row_id`` at ``revision``, as a start does, and key it from that value."""
    account = _row(row_id, revision)
    value = {'node': 'prompt_1', 'control': control.control_id, 'type': 'qdrant'}
    value = with_connection(value, CONNECTIONS[row_id], account)
    control.credentials = {'prompt_1': NodeCredential(account, NodeScopes((('collection', 'docs'),)), value)}
    control.refresh_global_key()


def _stops(ts, monkeypatch) -> List[Tuple[str, str]]:
    """Every ``stop_task`` the server starts, as ``(control key, reason)``, recorded in place of the stop."""
    stopped: List[Tuple[str, str]] = []

    async def stop_task(key, reason='user'):
        stopped.append((key, reason))
        return True

    monkeypatch.setattr(ts, 'stop_task', stop_task)
    return stopped


def _hold_old_global(control, monkeypatch, how: str) -> None:
    """Put ``control`` in a state whose work still holds the IGlobal it opened, one of the ways in ``HOLDS``."""
    if how == 'request':
        control.inflight = 1
    elif how == 'binding':
        monkeypatch.setattr(control.task, 'bindings_of', lambda key: 1 if key == control.key else 0)
    elif how == 'pipe':
        monkeypatch.setattr(control, 'open_pipes', {1: [object()]})
    else:
        # A listener or a scan: its own work runs on the engine's default slot for its whole life
        monkeypatch.setattr(control.task, 'self_driven', True)


@pytest.mark.asyncio
@pytest.mark.parametrize('revision', ['1', ''])
async def test_an_edit_of_a_connection_releases_every_iglobal_of_an_idle_control_on_it(
    catalog, engines, released, revision
):
    """Every slot of the control goes, whether the keyring keeps a revision or not: nothing is compared."""
    ts = _server()
    control = await _start(ts, _pipeline())
    _on_row(control, revision=revision)
    engine, key, credentials = control.task, control.global_key, control.credentials

    result = ts.connection_changed('row-1', revoked=False, may_see=lambda c: True)
    await _drain(ts)

    assert result == {'released': 1, 'stillHeld': 0, 'ended': 0, 'controls': [control.control_id]}
    # None: every configuration of the control, its own slot among them, every caller's
    assert released == [(engine, control.key)] and released.keys == [None]
    # The control's value and key are left as they are: its next fetch reads the row as it is now
    assert control.global_key == key and control.credentials is credentials


@pytest.mark.asyncio
@pytest.mark.parametrize('how', HOLDS)
async def test_an_edit_counts_a_control_whose_work_holds_the_old_iglobal_and_never_stops_it(
    catalog, engines, released, monkeypatch, how
):
    """Work under way keeps the old global until it ends: counted as still held, and an edit lets it finish."""
    ts = _server()
    control = await _start(ts, _pipeline())
    _on_row(control)
    _hold_old_global(control, monkeypatch, how)
    stopped = _stops(ts, monkeypatch)

    result = ts.connection_changed('row-1', revoked=False, may_see=lambda c: True)
    await _drain(ts)

    assert result == {'released': 1, 'stillHeld': 1, 'ended': 0, 'controls': [control.control_id]}
    assert stopped == []
    assert released.keys == [None]


@pytest.mark.asyncio
@pytest.mark.parametrize('how', HOLDS)
async def test_a_revocation_stops_a_control_whose_work_holds_the_old_secret(
    catalog, engines, released, monkeypatch, how
):
    """Disabled or deleted, the key must stop being used: a stop of work still holding it is started."""
    ts = _server()
    control = await _start(ts, _pipeline())
    _on_row(control)
    _hold_old_global(control, monkeypatch, how)
    stopped = _stops(ts, monkeypatch)

    result = ts.connection_changed('row-1', revoked=True, may_see=lambda c: True)
    await _drain(ts)

    assert result == {'released': 1, 'stillHeld': 1, 'ended': 1, 'controls': [control.control_id]}
    assert stopped == [(control.key, 'connection revoked')]
    assert released.keys == [None]


@pytest.mark.asyncio
async def test_a_revocation_ends_an_idle_control_on_it(catalog, engines, released, monkeypatch):
    """No work holds the old IGlobal, and the control still goes: kept, its every request would be refused."""
    ts = _server()
    control = await _start(ts, _pipeline())
    _on_row(control)
    engine = control.task
    stopped = _stops(ts, monkeypatch)

    result = ts.connection_changed('row-1', revoked=True, may_see=lambda c: True)
    await _drain(ts)

    assert result == {'released': 1, 'stillHeld': 0, 'ended': 1, 'controls': [control.control_id]}
    assert stopped == [(control.key, 'connection revoked')]
    assert released == [(engine, control.key)] and released.keys == [None]


@pytest.mark.asyncio
@pytest.mark.parametrize('how', ['stopping', 'none'])
async def test_a_control_with_no_live_engine_is_neither_released_nor_counted(
    catalog, engines, released, monkeypatch, how
):
    """An engine whose stop began holds no IGlobal a release reaches, and a control with no engine has none."""
    ts = _server()
    control = await _start(ts, _pipeline())
    _on_row(control)
    # Held work too: a control not counted is never stopped, whatever it looked like
    _hold_old_global(control, monkeypatch, 'request')
    stopped = _stops(ts, monkeypatch)
    if how == 'stopping':
        control.task.state = EngineState.STOPPING
    else:
        monkeypatch.setattr(control, 'task', None)

    result = ts.connection_changed('row-1', revoked=True, may_see=lambda c: True)
    await _drain(ts)

    assert result == {'released': 0, 'stillHeld': 0, 'ended': 0, 'controls': []}
    assert released == [] and stopped == []


def _waiting(control, monkeypatch, how: str) -> None:
    """Leave ``control`` waiting for its next request: moved by a restart, or dormant on its stopped engine."""
    if how == 'moved':
        monkeypatch.setattr(type(control), 'moved', property(lambda self: True))
    else:
        control.task.state = EngineState.STOPPED
        control.task.dormant_reason = 'ttl'


@pytest.mark.asyncio
@pytest.mark.parametrize('how', ['moved', 'dormant'])
async def test_a_revocation_ends_a_control_waiting_for_its_next_request(catalog, engines, released, monkeypatch, how):
    """Its next request would start an engine on the connection its start found, which is gone: it goes now."""
    ts = _server()
    control = await _start(ts, _pipeline())
    _on_row(control)
    _waiting(control, monkeypatch, how)
    stopped = _stops(ts, monkeypatch)

    result = ts.connection_changed('row-1', revoked=True, may_see=lambda c: True)
    await _drain(ts)

    # Nothing to release on an engine that is not running; the control is ended
    assert result == {'released': 0, 'stillHeld': 0, 'ended': 1, 'controls': [control.control_id]}
    assert stopped == [(control.key, 'connection revoked')] and released == []


@pytest.mark.asyncio
@pytest.mark.parametrize('how', ['moved', 'dormant'])
async def test_an_edit_leaves_a_control_waiting_for_its_next_request_as_it_was(
    catalog, engines, released, monkeypatch, how
):
    """Its next request builds new IGlobals, whose fetch reads the row as it is then: nothing to do now."""
    ts = _server()
    control = await _start(ts, _pipeline())
    _on_row(control)
    _waiting(control, monkeypatch, how)
    stopped = _stops(ts, monkeypatch)

    result = ts.connection_changed('row-1', revoked=False, may_see=lambda c: True)
    await _drain(ts)

    assert result == {'released': 0, 'stillHeld': 0, 'ended': 0, 'controls': []}
    assert stopped == [] and released == []


@pytest.mark.asyncio
async def test_a_control_that_cannot_be_counted_is_still_released_and_the_others_counted(
    catalog, engines, released, monkeypatch
):
    """One control whose state cannot be read: its release already went, and every other control is counted."""
    ts = _server()
    broken = await _start(ts, _pipeline())
    fine = await _start(ts, _other())
    _on_row(broken)
    _on_row(fine)
    _hold_old_global(fine, monkeypatch, 'request')
    stopped = _stops(ts, monkeypatch)

    def unreadable(key):
        raise RuntimeError('unreadable')

    monkeypatch.setattr(broken.task, 'bindings_of', unreadable)

    result = ts.connection_changed('row-1', revoked=True, may_see=lambda c: True)
    await _drain(ts)

    assert sorted(key for _, key in released) == sorted([broken.key, fine.key])
    assert result['released'] == 2 and result['stillHeld'] == 1 and result['ended'] == 2
    assert sorted(stopped) == sorted([(broken.key, 'connection revoked'), (fine.key, 'connection revoked')])


@pytest.mark.asyncio
async def test_a_control_on_another_row_is_left_as_it_was(catalog, engines, released, monkeypatch):
    """Only the controls whose credentials name the row written: another row's key, value and slots stay."""
    ts = _server()
    mine = await _start(ts, _pipeline())
    theirs = await _start(ts, _other())
    _on_row(mine, 'row-1')
    _on_row(theirs, 'row-2')
    _hold_old_global(theirs, monkeypatch, 'request')
    their_key, their_credentials = theirs.global_key, theirs.credentials
    stopped = _stops(ts, monkeypatch)

    result = ts.connection_changed('row-1', revoked=True, may_see=lambda c: True)
    await _drain(ts)

    assert result == {'released': 1, 'stillHeld': 0, 'ended': 1, 'controls': [mine.control_id]}
    assert theirs.global_key == their_key and theirs.credentials is their_credentials
    assert released == [(mine.task, mine.key)] and stopped == [(mine.key, 'connection revoked')]

    # A row no control runs on reaches none
    nothing = ts.connection_changed('row-9', revoked=True, may_see=lambda c: True)
    assert nothing == {'released': 0, 'stillHeld': 0, 'ended': 0, 'controls': []}


@pytest.mark.asyncio
async def test_a_control_the_caller_may_not_see_is_counted_and_never_named(catalog, engines, released, monkeypatch):
    """The reply names a control's id only where the caller may see it; the counts are every control's."""
    ts = _server()
    shown = await _start(ts, _pipeline())
    hidden = await _start(ts, _other())
    _on_row(shown)
    _on_row(hidden)
    _hold_old_global(hidden, monkeypatch, 'request')
    stopped = _stops(ts, monkeypatch)

    result = ts.connection_changed('row-1', revoked=True, may_see=lambda c: c is shown)
    await _drain(ts)

    assert result == {'released': 2, 'stillHeld': 1, 'ended': 2, 'controls': [shown.control_id]}
    # The hidden control is reached too: its old IGlobals released and its stop started
    assert sorted(stopped) == sorted([(shown.key, 'connection revoked'), (hidden.key, 'connection revoked')])
    assert sorted(key for _, key in released) == sorted([shown.key, hidden.key])

    # A caller who may see none of them is told the counts alone
    result = ts.connection_changed('row-1', revoked=False, may_see=lambda c: False)
    await _drain(ts)
    assert result == {'released': 2, 'stillHeld': 1, 'ended': 0, 'controls': []}


@pytest.mark.asyncio
async def test_a_revocation_stops_a_self_driven_source_that_is_still_starting(catalog, engines, released, monkeypatch):
    """A listener still starting may already hold what it fetched; no release reaches it before it runs: it is stopped."""
    ts = _server()
    control = await _start(ts, _pipeline())
    _on_row(control)
    monkeypatch.setattr(control.task, 'self_driven', True)
    monkeypatch.setattr(control.task, 'state', EngineState.STARTING)
    stopped = _stops(ts, monkeypatch)

    result = ts.connection_changed('row-1', revoked=True, may_see=lambda c: True)
    await _drain(ts)

    # Held and stopped, never counted as released: nothing was sent to the engine
    assert result == {'released': 0, 'stillHeld': 1, 'ended': 1, 'controls': [control.control_id]}
    assert stopped == [(control.key, 'connection revoked')] and released == []


@pytest.mark.asyncio
async def test_an_edit_leaves_a_starting_source_alone(catalog, engines, released, monkeypatch):
    """An edit stops nothing: the source's next IGlobal reads the row as it is then."""
    ts = _server()
    control = await _start(ts, _pipeline())
    _on_row(control)
    monkeypatch.setattr(control.task, 'state', EngineState.STARTING)
    monkeypatch.setattr(control.task, 'self_driven', True)
    stopped = _stops(ts, monkeypatch)

    result = ts.connection_changed('row-1', revoked=False, may_see=lambda c: True)
    await _drain(ts)

    assert result == {'released': 0, 'stillHeld': 0, 'ended': 0, 'controls': []}
    assert stopped == [] and released == []


@pytest.mark.asyncio
async def test_a_revocation_ends_a_control_whose_request_engine_is_still_starting(
    catalog, engines, released, monkeypatch
):
    """Its engine holds no IGlobal yet, but every node it starts would fetch the revoked connection: it goes."""
    ts = _server()
    control = await _start(ts, _pipeline())
    _on_row(control)
    monkeypatch.setattr(control.task, 'state', EngineState.STARTING)
    stopped = _stops(ts, monkeypatch)

    result = ts.connection_changed('row-1', revoked=True, may_see=lambda c: True)
    await _drain(ts)

    assert result == {'released': 0, 'stillHeld': 0, 'ended': 1, 'controls': [control.control_id]}
    assert stopped == [(control.key, 'connection revoked')] and released == []


@pytest.mark.asyncio
@pytest.mark.parametrize('revoked', [True, False], ids=['revocation', 'edit'])
async def test_a_release_the_engine_was_not_told_stops_the_control_only_on_a_revocation(
    catalog, engines, monkeypatch, revoked
):
    """The data channel failed: a revocation ends the control whatever the release did; an edit waits."""
    ts = _server()
    control = await _start(ts, _pipeline())
    _on_row(control)
    tried: List[str] = []

    async def release_fails(self, control_id, global_key=None):
        tried.append(control_id)
        return False

    monkeypatch.setattr(TaskEngine, 'release_globals', release_fails)
    stopped = _stops(ts, monkeypatch)

    result = ts.connection_changed('row-1', revoked=revoked, may_see=lambda c: True)
    await _drain(ts)

    assert tried == [control.key]
    assert result['released'] == 1
    assert stopped == ([(control.key, 'connection revoked')] if revoked else [])


@pytest.mark.asyncio
async def test_shape_change_restart_with_open_binding_releases_retired_globals_before_rejoin(
    catalog, engines, monkeypatch
):
    """A pipe held across a shape-changing restart retires old IGlobals before any concurrent rejoin opens."""
    ts = _server()
    control = await _start(ts, _pipeline())
    first_engine = control.task
    first_engine.admit_binding('held-pipe', control.key, _account('user-a'))
    seen: List[Tuple[str, Any]] = []
    gate = asyncio.Event()

    async def release(self, control_id, global_key=None):
        await gate.wait()
        seen.append((control_id, global_key))
        return True

    monkeypatch.setattr(TaskEngine, 'release_globals', release)
    conn = MagicMock()
    conn._account_info = _account('user-a')

    rewired = _pipeline()
    rewired['components'][1]['input'] = [{'lane': 'text', 'from': 'webhook_1'}]
    await ts.restart_task({'arguments': {'token': control.control_id, 'pipeline': rewired}}, conn=conn)
    assert control.finishing_on(first_engine)

    await ts.restart_task({'arguments': {'token': control.control_id, 'pipeline': _pipeline()}}, conn=conn)
    rejoin_a = asyncio.create_task(ts.ensure_engine(control))
    rejoin_b = asyncio.create_task(ts.ensure_engine(control))
    await asyncio.sleep(0)
    assert not rejoin_a.done() and not rejoin_b.done() and seen == []

    # Cancelling one caller does not cancel the shared release or clear the pending rejoin
    rejoin_a.cancel()
    with pytest.raises(asyncio.CancelledError):
        await rejoin_a
    assert not rejoin_b.done() and control.moved

    gate.set()
    assert await rejoin_b is first_engine
    assert seen == [(control.key, None)]


@pytest.mark.asyncio
async def test_rejoin_release_wait_times_out_leaving_control_moved(catalog, engines, monkeypatch):
    """A wedged IGlobal release times out cleanly, keeps the control moved, and does not cancel the shared release."""
    from ai.modules.task import task_server as ts_mod
    from ai.modules.task.types import TaskError

    monkeypatch.setattr(ts_mod, 'CONST_REJOIN_RELEASE_TIMEOUT', 0.05)
    ts = _server()
    control = await _start(ts, _pipeline())
    first_engine = control.task
    first_engine.admit_binding('held-pipe', control.key, _account('user-a'))
    gate = asyncio.Event()
    cancelled = False

    async def hung_release(self, control_id, global_key=None):
        nonlocal cancelled
        try:
            await gate.wait()
            return True
        except asyncio.CancelledError:
            cancelled = True
            raise

    monkeypatch.setattr(TaskEngine, 'release_globals', hung_release)
    conn = MagicMock()
    conn._account_info = _account('user-a')

    rewired = _pipeline()
    rewired['components'][1]['input'] = [{'lane': 'text', 'from': 'webhook_1'}]
    await ts.restart_task({'arguments': {'token': control.control_id, 'pipeline': rewired}}, conn=conn)
    await ts.restart_task({'arguments': {'token': control.control_id, 'pipeline': _pipeline()}}, conn=conn)

    with pytest.raises(TaskError, match='timed out waiting for retired resources') as err:
        await ts.ensure_engine(control)
    assert err.value.code == TaskError.ENGINE_UNAVAILABLE
    assert control.moved
    assert not cancelled

    gate.set()
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_rejoin_release_loop_clears_already_done_pending_task_without_spinning(catalog, engines):
    """A completed release still tracked before its done callback runs does not spin the loop."""
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task

    done_task = asyncio.create_task(asyncio.sleep(0, result=True))
    await done_task
    ts._rejoin_releases._pending[(id(engine), control.key)] = {done_task}

    await asyncio.wait_for(ts._await_rejoin_releases(control, engine.engine_key), timeout=1.0)
    assert not ts._rejoin_releases.has_pending(engine, control.key)


@pytest.mark.asyncio
async def test_rejoin_refuses_when_drain_release_and_retry_both_fail_on_running_engine(catalog, engines, monkeypatch):
    """If both initial drain release and retry return False on a running engine, rejoin fails closed instead of taking the hold."""
    from ai.modules.task.types import TaskError

    ts = _server()
    control = await _start(ts, _pipeline())
    first_engine = control.task
    first_engine.admit_binding('held-pipe', control.key, _account('user-a'))
    outcomes = [False, False, True]

    async def flaky_release(self, control_id, global_key=None):
        return outcomes.pop(0)

    monkeypatch.setattr(TaskEngine, 'release_globals', flaky_release)
    conn = MagicMock()
    conn._account_info = _account('user-a')

    rewired = _pipeline()
    rewired['components'][1]['input'] = [{'lane': 'text', 'from': 'webhook_1'}]
    await ts.restart_task({'arguments': {'token': control.control_id, 'pipeline': rewired}}, conn=conn)
    await ts.restart_task({'arguments': {'token': control.control_id, 'pipeline': _pipeline()}}, conn=conn)

    with pytest.raises(TaskError, match='could not release retired resources') as err:
        await ts.ensure_engine(control)
    assert err.value.code == TaskError.ENGINE_UNAVAILABLE
    assert err.value.address == control.address
    assert err.value.engineKey == first_engine.engine_key
    assert control.moved

    # Once a later retry succeeds, rejoin proceeds onto the engine.
    assert await ts.ensure_engine(control) is first_engine
    assert not control.moved


@pytest.mark.asyncio
async def test_rejoin_pending_release_identity_check_preserves_concurrent_retry_bucket(catalog, engines, monkeypatch):
    """A second waiter finishing an empty old pending bucket does not pop a newer retry bucket created by the first waiter."""
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    fail_gate = asyncio.Event()
    retry_started = asyncio.Event()
    retry_gate = asyncio.Event()
    retries = 0

    async def failing_initial():
        await fail_gate.wait()
        return False

    async def gated_retry(self, control_id, global_key=None):
        nonlocal retries
        retries += 1
        retry_started.set()
        await retry_gate.wait()
        return True

    monkeypatch.setattr(TaskEngine, 'release_globals', gated_retry)
    t_fail = asyncio.create_task(failing_initial())
    ts._rejoin_releases.track(engine, control.key, t_fail)

    w1 = asyncio.create_task(ts._await_rejoin_releases(control, engine.engine_key))
    w2 = asyncio.create_task(ts._await_rejoin_releases(control, engine.engine_key))
    await asyncio.sleep(0)

    fail_gate.set()
    await asyncio.wait_for(retry_started.wait(), timeout=2)
    await asyncio.sleep(0)

    # w1 created a retry in a new bucket; w2 must still wait for it rather than popping the new mapping and returning early.
    assert ts._rejoin_releases.has_pending(engine, control.key)
    assert not w1.done() and not w2.done()

    retry_gate.set()
    await asyncio.wait_for(asyncio.gather(w1, w2), timeout=2)
    assert retries == 1
    assert not ts._rejoin_releases.has_pending(engine, control.key)


@pytest.mark.asyncio
async def test_rejoin_pooled_release_failure_persists_across_rejoin_attempts_until_acknowledged(
    catalog, engines, monkeypatch
):
    """A failed pooled release and failed retry stay pending on that engine so subsequent rejoin attempts still retry."""
    from ai.modules.task.types import TaskError

    ts = _server()
    control = await _start(ts, _pipeline())
    first_engine = control.task
    first_engine.acquire('other-holder', ttl=3600, ages=True)
    outcomes = [False, False, False, True]
    calls = 0

    async def flaky_release(self, control_id, global_key=None):
        nonlocal calls
        calls += 1
        return outcomes.pop(0)

    monkeypatch.setattr(TaskEngine, 'release_globals', flaky_release)
    conn = MagicMock()
    conn._account_info = _account('user-a')

    # Move off first_engine with no open bindings while other-holder keeps first_engine running (no drain retained).
    rewired = _pipeline()
    rewired['components'][1]['input'] = [{'lane': 'text', 'from': 'webhook_1'}]
    await ts.restart_task({'arguments': {'token': control.control_id, 'pipeline': rewired}}, conn=conn)
    assert not control.finishing_on(first_engine)
    assert first_engine.state is EngineState.RUNNING

    # Restart back onto first_engine's shape and let the initial background release finish with False.
    await ts.restart_task({'arguments': {'token': control.control_id, 'pipeline': _pipeline()}}, conn=conn)
    await asyncio.sleep(0)
    assert calls == 1

    # First rejoin attempt retries release -> False -> fails closed.
    with pytest.raises(TaskError, match='could not release retired resources') as err1:
        await ts.ensure_engine(control)
    assert err1.value.code == TaskError.ENGINE_UNAVAILABLE
    assert control.moved
    assert calls == 2

    # Second rejoin attempt must STILL see the unacknowledged failure and retry -> False -> fails closed again.
    with pytest.raises(TaskError, match='could not release retired resources') as err2:
        await ts.ensure_engine(control)
    assert err2.value.code == TaskError.ENGINE_UNAVAILABLE
    assert control.moved
    assert calls == 3

    # Third rejoin attempt retries -> True -> clears the failure and rejoins first_engine.
    assert await ts.ensure_engine(control) is first_engine
    assert not control.moved
    assert calls == 4
    assert not ts._rejoin_releases.has_failed(first_engine, control.key)


@pytest.mark.asyncio
async def test_a_release_that_already_finished_answers_after_the_rejoin_deadline(catalog, engines):
    """An earlier wait used up the rejoin's deadline: a release that already finished still answers with its result."""
    import time

    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    for result in (True, False):
        done = asyncio.create_task(asyncio.sleep(0, result=result))
        await done
        assert await ts._rejoin_releases._shield(done, control, engine.engine_key, time.monotonic() - 1) is result
    pending = asyncio.create_task(asyncio.Event().wait())
    with pytest.raises(TaskError, match='timed out waiting for retired resources'):
        await ts._rejoin_releases._shield(pending, control, engine.engine_key, time.monotonic() - 1)
    pending.cancel()


@pytest.mark.asyncio
async def test_a_rejoin_whose_engine_starts_a_release_of_the_control_after_the_wait_is_refused(
    catalog, engines, monkeypatch
):
    """A release of the control's retired resources on the engine begins after the rejoin's wait and before its hold:
    the hold is refused (send the request again), never taken while that release can still end the new slots.
    """
    ts = _server()
    control = await _start(ts, _pipeline())
    first_engine = control.task
    first_engine.acquire('other-holder', ttl=3600, ages=True)

    async def released(self, control_id, global_key=None):
        return True

    monkeypatch.setattr(TaskEngine, 'release_globals', released)
    conn = MagicMock()
    conn._account_info = _account('user-a')
    rewired = _pipeline()
    rewired['components'][1]['input'] = [{'lane': 'text', 'from': 'webhook_1'}]
    await ts.restart_task({'arguments': {'token': control.control_id, 'pipeline': rewired}}, conn=conn)
    await ts.restart_task({'arguments': {'token': control.control_id, 'pipeline': _pipeline()}}, conn=conn)
    await asyncio.sleep(0)

    gate = asyncio.Event()
    waited = ts._await_rejoin_releases

    async def release_begins_after_the_wait(control_arg, engine_key):
        await waited(control_arg, engine_key)

        async def late_release():
            await gate.wait()
            return True

        ts._rejoin_releases.track(first_engine, control.key, asyncio.create_task(late_release()))

    monkeypatch.setattr(ts, '_await_rejoin_releases', release_begins_after_the_wait)
    with pytest.raises(TaskError, match='send the request again') as err:
        await ts.ensure_engine(control)
    assert err.value.code == TaskError.ENGINE_UNAVAILABLE
    assert control.moved
    assert control.key not in first_engine.holds

    # Once it settled, the request sent again joins
    gate.set()
    for _ in range(10):
        await asyncio.sleep(0)
    monkeypatch.setattr(ts, '_await_rejoin_releases', waited)
    assert await ts.ensure_engine(control) is first_engine
    assert not control.moved


@pytest.mark.asyncio
async def test_a_hold_released_on_an_engine_others_keep_running_forgets_its_profiled_engine(catalog, engines):
    """The control's profiler session there ended with its hold: the control no longer names that engine as the one it
    profiles, so a later crash of it is not reported as the control's lost session.
    """
    ts = _server()
    control = await _start(ts, _pipeline())
    engine = control.task
    engine.acquire('other-holder', ttl=3600, ages=True)
    engine._send_data = AsyncMock(return_value={'body': {'status': 'released'}})
    gen, _ = engine.claim_profiler(control.key)
    assert engine.confirm_profiler(control.key, gen)
    control.profile_engine = engine

    await ts.release_hold(engine, control, 'test')

    assert engine.state is EngineState.RUNNING and control.key not in engine.holds
    assert control.profile_engine is None


@pytest.mark.asyncio
async def test_release_globals_times_out_on_wedged_send_so_later_rejoin_can_retry(catalog, engines, monkeypatch):
    """A hung release_globals RPC times out instead of permanently blocking subsequent rejoin retries."""
    monkeypatch.setattr(task_engine, 'CONST_RELEASE_GLOBALS_TIMEOUT', 0.05)
    ts = _server()
    control = await _start(ts, _pipeline())
    first_engine = control.task
    first_engine.acquire('other-holder', ttl=3600, ages=True)

    attempts = 0
    hang = asyncio.Event()

    async def send_data(frame):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            await hang.wait()
        return {'body': {'ok': True}}

    monkeypatch.setattr(first_engine, '_send_data', send_data)
    conn = MagicMock()
    conn._account_info = _account('user-a')

    # Move off first_engine so background release_globals hangs until its own timeout expires.
    rewired = _pipeline()
    rewired['components'][1]['input'] = [{'lane': 'text', 'from': 'webhook_1'}]
    await ts.restart_task({'arguments': {'token': control.control_id, 'pipeline': rewired}}, conn=conn)
    await ts.restart_task({'arguments': {'token': control.control_id, 'pipeline': _pipeline()}}, conn=conn)

    # Once the first release times out, rejoin retries with a fresh release_globals RPC and succeeds.
    assert await asyncio.wait_for(ts.ensure_engine(control), timeout=2.0) is first_engine
    assert attempts == 2
    assert not control.moved
    assert not ts._rejoin_releases.has_failed(first_engine, control.key)
    assert not ts._rejoin_releases.has_pending(first_engine, control.key)


@pytest.mark.asyncio
@pytest.mark.parametrize('revoked', [False, True], ids=['edit', 'revocation'])
async def test_await_live_controls_waits_for_release_globals_to_finish_before_returning(
    catalog, engines, monkeypatch, revoked
):
    """credentials.update/delete must not report released: N before release_globals finishes on the engine."""
    from ai.modules.task.commands.cmd_credentials import CredentialsCommands

    ts = _server()
    control = await _start(ts, _pipeline())
    _on_row(control)
    finished = False

    async def slow_release(self, control_id, global_key=None):
        nonlocal finished
        await asyncio.sleep(0.03)
        finished = True
        return True

    monkeypatch.setattr(TaskEngine, 'release_globals', slow_release)
    cmd = CredentialsCommands.__new__(CredentialsCommands)
    cmd._server = ts
    cmd._account_info = None

    result = await cmd._await_live_controls('row-1', revoked=revoked)

    assert result is not None and result['released'] == 1
    assert finished is True, 'returned before release_globals finished on the engine'


@pytest.mark.asyncio
async def test_wait_connection_releases_is_bounded_by_timeout(catalog, engines, monkeypatch):
    """A hung engine release does not hang wait_connection_releases past its timeout."""
    ts = _server()
    control = await _start(ts, _pipeline())
    _on_row(control)
    gate = asyncio.Event()

    async def hung_release(self, control_id, global_key=None):
        await gate.wait()
        return True

    monkeypatch.setattr(TaskEngine, 'release_globals', hung_release)
    pending: List[asyncio.Task] = []
    result = ts.connection_changed('row-1', revoked=False, may_see=lambda c: True, _pending=pending)
    assert result['released'] == 1 and len(pending) == 1

    await ts.wait_connection_releases('row-1', pending, timeout=0.05)
    assert not pending[0].done()
    gate.set()
    await _drain(ts)


@pytest.mark.asyncio
async def test_two_controls_with_the_same_address_report_distinct_control_ids(catalog, engines, released, monkeypatch):
    """Two controls of one project_id share an address (control.id) but must appear in controls by control_id."""
    ts = _server()
    first = await _start(ts, _pipeline(), user='user-a')
    second = await _start(ts, _pipeline(), user='user-b')
    assert first.id == second.id and first.control_id != second.control_id
    _on_row(first)
    _on_row(second)
    _hold_old_global(first, monkeypatch, 'request')
    _hold_old_global(second, monkeypatch, 'request')
    _stops(ts, monkeypatch)

    result = ts.connection_changed('row-1', revoked=True, may_see=lambda c: True)
    await _drain(ts)

    assert sorted(result['controls']) == sorted([first.control_id, second.control_id])
    assert first.id not in result['controls']


# =============================================================================
# A PERSON WHO CAN NO LONGER REACH A CONNECTION
# =============================================================================

#: The reason a run of a person who can no longer reach its connection ends with.
UNREACHABLE = 'connection no longer reachable'


@pytest.mark.asyncio
async def test_a_person_who_lost_reach_to_a_row_has_their_control_on_it_ended_and_no_one_elses(
    catalog, engines, released, monkeypatch
):
    """Failing first: removed from the team that owns a connection, a person's run on it went on using it.

    Only that person's control ends; another person's control on the same row runs on, since the row stays valid.
    """
    ts = _server()
    mine = await _start(ts, _pipeline())
    theirs = await _start(ts, _pipeline(), user='user-b')
    _on_row(mine)
    _on_row(theirs)
    stopped = _stops(ts, monkeypatch)

    ended = ts.reach_lost('user-a', ['row-1'])
    await _drain(ts)

    assert ended == 1
    assert stopped == [(mine.key, UNREACHABLE)]
    assert released == [(mine.task, mine.key)]


@pytest.mark.asyncio
async def test_a_person_who_lost_reach_to_a_row_keeps_their_control_on_another_row(
    catalog, engines, released, monkeypatch
):
    """Only the rows named: the person's control on a row they still reach is neither released nor stopped."""
    ts = _server()
    on_lost = await _start(ts, _pipeline())
    on_kept = await _start(ts, _other())
    _on_row(on_lost, 'row-1')
    _on_row(on_kept, 'row-2')
    stopped = _stops(ts, monkeypatch)

    ended = ts.reach_lost('user-a', ['row-1'])
    await _drain(ts)

    assert ended == 1
    assert stopped == [(on_lost.key, UNREACHABLE)]
    assert released == [(on_lost.task, on_lost.key)]


@pytest.mark.asyncio
@pytest.mark.parametrize('how', HOLDS)
async def test_a_person_who_lost_reach_has_the_iglobals_of_their_running_control_released(
    catalog, engines, released, monkeypatch, how
):
    """Failing first: the slot built from the row kept serving the person after they lost reach to it."""
    ts = _server()
    control = await _start(ts, _pipeline())
    _on_row(control)
    _hold_old_global(control, monkeypatch, how)
    engine = control.task
    stopped = _stops(ts, monkeypatch)

    assert ts.reach_lost('user-a', ['row-1']) == 1
    await _drain(ts)

    # None: every configuration of the control, every caller's slot of it
    assert released == [(engine, control.key)] and released.keys == [None]
    assert stopped == [(control.key, UNREACHABLE)]


@pytest.mark.asyncio
@pytest.mark.parametrize('how', ['starting', 'moved', 'dormant'])
async def test_a_person_who_lost_reach_has_their_starting_or_waiting_control_ended(
    catalog, engines, released, monkeypatch, how
):
    """Its engine holds no IGlobal, but its next node or request would fetch the row: it goes, with nothing released."""
    ts = _server()
    control = await _start(ts, _pipeline())
    _on_row(control)
    if how == 'starting':
        monkeypatch.setattr(control.task, 'state', EngineState.STARTING)
    else:
        _waiting(control, monkeypatch, how)
    stopped = _stops(ts, monkeypatch)

    assert ts.reach_lost('user-a', ['row-1']) == 1
    await _drain(ts)

    assert stopped == [(control.key, UNREACHABLE)] and released == []


@pytest.mark.asyncio
async def test_a_control_on_the_row_only_through_another_callers_fetch_is_not_ended(
    catalog, engines, released, monkeypatch
):
    """A row another caller's fetch chose on the person's control (``caller_rows``) is not the control's own."""
    ts = _server()
    control = await _start(ts, _pipeline())
    _on_row(control, 'row-2')
    control.caller_rows.add('row-1')
    stopped = _stops(ts, monkeypatch)

    assert ts.reach_lost('user-a', ['row-1']) == 0
    await _drain(ts)

    assert stopped == [] and released == []


@pytest.mark.asyncio
async def test_an_empty_row_list_does_nothing(catalog, engines, released, monkeypatch):
    """No rows named: no control of the person is touched, whatever rows it runs on."""
    ts = _server()
    control = await _start(ts, _pipeline())
    _on_row(control)
    stopped = _stops(ts, monkeypatch)

    assert ts.reach_lost('user-a', []) == 0
    await _drain(ts)

    assert stopped == [] and released == []
    assert ts._task_control[control.key] is control


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'user_id, row_ids',
    [('', ['row-1']), ('user-a', ['']), ('user-a', ['r' * 257]), ('user-a', 'row-1')],
    ids=['no-user', 'empty-row', 'long-row', 'one-string'],
)
async def test_an_id_the_bus_would_not_carry_is_refused_before_anything_is_done(
    catalog, engines, released, monkeypatch, user_id, row_ids
):
    """Each id is checked as the bus checks it, before any control is touched."""
    ts = _server()
    control = await _start(ts, _pipeline())
    _on_row(control)
    stopped = _stops(ts, monkeypatch)

    with pytest.raises(ValueError):
        ts.reach_lost(user_id, row_ids)
    await _drain(ts)

    assert stopped == [] and released == []


@pytest.mark.asyncio
async def test_a_start_that_found_the_row_before_the_person_lost_reach_is_refused_at_its_registration(
    catalog, engines, released, monkeypatch
):
    """Failing first: the start found the row for the person, who lost reach to it before the control was registered:
    the event's walk found no control, and the run would have gone on using the row.
    """
    ts = _server()
    limit_of = ts._concurrency_limit_of

    async def lost_meanwhile(control):
        _on_row(control)
        assert ts.reach_lost('user-a', ['row-1']) == 0
        return await limit_of(control)

    ts._concurrency_limit_of = lost_meanwhile
    with pytest.raises(TaskError) as refused:
        await _start(ts, _pipeline())

    assert getattr(refused.value, 'reason', None) == UNREACHABLE
    assert not ts._task_control.values()
