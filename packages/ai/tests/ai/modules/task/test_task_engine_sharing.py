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

"""Named-pipes runtime model: TaskControl / TaskEngine split (plan section 14, Step 3; C.22, C.25).

One engine per SHAPE: controls are the callers' views (owner, rung,
``project_id``, resolved config, billing, ttl, parameters), handled by a
control id and identified by their configuration; engines are processes
keyed by the shape of the spec (providers, wiring, source) and its node
versions, bare on every rung, where every caller's control of one shape holds
one engine (an isolated run and a self-driven source keep an owner; a
RocketRide cloud database node does not, R7). Specs that share a shape share
an engine whatever their configuration or owner; a spec differing in
configuration under the same ``project_id`` is another control on that
engine. Terminate releases a hold; the
engine stops with its last hold; publisher disable releases the
deployment's holds; an operator, or the owner the key names, may stop an
engine outright.
A control entitles its caller to an engine but does not keep it running: the
engine stops on its own inactivity timer (``CONST_ENGINE_IDLE_TTL``; a ttl-0
holder pins it) or at once with its last hold, and a request through a
control whose engine stopped starts it again under the same key. So does a
request through a control whose engine crashed after it had confirmed running;
an engine that never confirmed running is not retried.
"""

from __future__ import annotations

import itertools
import asyncio
import copy
import time
from types import MethodType, SimpleNamespace
from typing import Any, Callable, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest
import rocketlib
from rocketride import EVENT_TYPE
from rocketride.types.task import TASK_STATE

from ai.account.audience import audience_fields
from ai.account.models import AccountInfo
from ai.common import node_config
from ai.constants import CONST_DEFAULT_MAX_THREADS, CONST_ENGINE_IDLE_TTL, CONST_SPEND_ALLOW_MAX_SECONDS
from ai.modules.task import credit_watch, deploy_events, run_log, task_control, task_engine, task_server
from ai.modules.task.commands.cmd_data import DataCommands
from ai.modules.task.commands.cmd_task import TaskCommands
from ai.modules.task.task_control import RESOLVE_ATTACH, DeploymentRef, TaskControl
from ai.modules.task.engine_key import (
    engine_content,
    key_control,
    key_owner,
    pipeline_stack,
    properties_digest,
    qualified_key,
    stack_order,
    written_config_digest,
)
from ai.modules.task.task_engine import TaskEngine, component_facts
from ai.modules.task.task_server import ControlRegistry, EngineRegistry, Resolution, TaskServer, _RejoinReleases
from ai.modules.task.types import EngineState, TaskError
from ai.modules.task.trace_owner import TraceOwners
from tests.loop_sleep import patch_module_sleep

from .test_task_server import _bound_ttl_pushes


# =============================================================================
# A SMALL CATALOG
# =============================================================================

#: Resolved-config defaults per provider: what the resolver applies to a
#: stored config. ``local_tool`` is not a catalog node (a custom node in the
#: engine's ``nodes/`` folder): it shares by shape like any other node (plan 4.4).
DEFAULTS: Dict[str, Dict[str, Any]] = {
    'rocketride.webhook': {'type': 'rocketride.webhook', 'mode': 'Source', 'hideForm': True},
    'rocketride.prompt': {'instructions': ['Answer the question.'], 'maxTokens': 1024, 'stream': False, 'label': ''},
    'rocketride.local_tool': {'depth': 1},
    'rocketride.rocketride_sql': {'scope': 'org'},
    'rocketride.tool_pipe': {'tool_description': '', 'return_type': 'text'},
}
PATHS = {
    'rocketride.webhook': 'nodes.webhook',
    'rocketride.prompt': 'nodes.prompt',
    'rocketride.local_tool': 'nodes.local_tool',
    'rocketride.tool_pipe': 'nodes.tool_pipe',
}
#: The catalog's ``classType`` words, as the services declare them.
CLASSES = {
    'rocketride.webhook': ['source', 'webhook'],
    'rocketride.prompt': ['llm'],
    'rocketride.local_tool': ['tool'],
    'rocketride.rocketride_sql': ['database'],
    'rocketride.tool_pipe': ['tool'],
}
#: The ``sourceKind`` each service declares: the webhook and the Pipeline Tool
#: are request sources; a service that declares none (a prompt, a tool) is a
#: scan, so as the entry source it drives itself (a listener's shape).
KINDS = {'rocketride.webhook': 'request', 'rocketride.tool_pipe': 'request'}
#: The keys each provider flags ``param`` (what a pipeline may expose per call).
PARAMS = {'rocketride.prompt': ('instructions',)}
#: The declared type of each leaf, as a leaf descriptor would say it.
TYPES = {bool: 'boolean', int: 'integer', float: 'number', str: 'string', list: 'array'}


class _View:
    """The slice of a resolved ConfigView the server reads: values, param keys, paths, descriptors, overlay."""

    def __init__(self, provider, config):
        """Defaults with the stored config on top."""
        self._defaults = DEFAULTS[provider]
        self._values = {**self._defaults, **(config or {})}
        self.param_keys = frozenset(PARAMS.get(provider, ()))
        self.param_paths = self.param_keys

    def to_dict(self):
        return dict(self._values)

    def get(self, key, default=None):
        return self._values.get(key, default)

    def __iter__(self):
        return iter(self._values)

    def __contains__(self, key):
        return key in self._values

    def path_of(self, key):
        return key

    def leaf_path(self, key):
        return key if key in self._values else None

    def descriptor_of(self, key):
        return {'type': TYPES.get(type(self._defaults.get(key)), 'string')}

    def overlay(self, params, names=None):
        # As ConfigView.overlay: a refusal calls each setting by the name ``names`` gives it, else by its key
        for key, value in params.items():
            label = (names or {}).get(key, key)
            if key not in self.param_keys:
                raise rocketlib.ConfigError(f'"{label}" is not a parameter of this node')
            if not isinstance(value, (str, list)):
                raise rocketlib.ConfigError(f'"{label}" must be a string')
        return self


@pytest.fixture
def catalog(monkeypatch):
    """Resolve configs against DEFAULTS; the service definitions carry PATHS, CLASSES and KINDS."""

    def resolve(provider, config):
        if provider not in DEFAULTS:
            raise ValueError(f'The service {provider} was not found')
        return _View(provider, config)

    def definition(provider):
        # A service declares its sourceKind only where KINDS names one
        declared = {'path': PATHS.get(provider, ''), 'classType': list(CLASSES.get(provider, []))}
        if provider in KINDS:
            declared['sourceKind'] = KINDS[provider]
        return declared

    monkeypatch.setattr(task_engine, 'resolve_node_config', resolve)
    monkeypatch.setattr(node_config, 'resolve_node_config', resolve)
    monkeypatch.setattr(rocketlib, 'getServiceDefinition', definition)
    return CLASSES


@pytest.fixture
def engines(monkeypatch):
    """Engines that 'start' (and confirm running) and 'stop' without a subprocess; returns the stop log."""
    stopped: List[tuple] = []

    async def start(self):
        # The subprocess reports its service up at once
        self.state = EngineState.STARTING
        self._confirm_running()

    async def stop(self, reason='user', graceful=False):
        stopped.append((self, reason))
        self._stop_reason = reason
        self.state = EngineState.STOPPED
        self._status.state = 6  # CANCELLED

    async def terminated(self):
        return None

    monkeypatch.setattr(TaskEngine, 'start_task', start)
    monkeypatch.setattr(TaskEngine, 'stop_task', stop)
    monkeypatch.setattr(TaskEngine, 'wait_terminated', terminated)
    # The engines never end, so a run log one opens (an object error's output line) is never closed: each test
    # gets a registry of its own, or that writer is found as the live one of its stream by the next test's run
    monkeypatch.setattr(run_log, 'WRITERS', {})
    return stopped


class _Clock:
    """A monotonic clock the test moves by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def members(monkeypatch):
    """The account counts every person a member of every org: a personal publication's run with no person starts."""
    import ai.account

    async def is_org_member(org_id, user_id):
        return True

    monkeypatch.setattr(ai.account.account, 'is_org_member', is_org_member)


@pytest.fixture
def clock(monkeypatch):
    """Drive the idle clocks of controls, engines and the ttl pass, and the credit watch's, by hand."""
    fake_clock = _Clock()
    fake_time = SimpleNamespace(**{name: getattr(time, name) for name in dir(time) if not name.startswith('_')})
    fake_time.monotonic = lambda: fake_clock.now
    for module in (credit_watch, task_control, task_engine, task_server):
        monkeypatch.setattr(module, 'time', fake_time)
    return fake_clock


# =============================================================================
# HELPERS
# =============================================================================


def _server() -> TaskServer:
    """A TaskServer shell with the control and engine registries."""
    ts = TaskServer.__new__(TaskServer)
    ts._engines_stopping = set()
    ts._task_control = ControlRegistry()
    ts._rejoin_releases = _RejoinReleases(ts._release_control_globals)
    ts._engines = EngineRegistry(on_unregister=ts._rejoin_releases.forget_engine)
    ts._engine_unavailable = {}
    ts.trace_owners = TraceOwners()
    ts._deployment_revoked = {}
    ts._engine_ids = itertools.count(1)
    ts._node_id = 1
    ts._engine_restarts = {}
    ts._pending_listener_restarts = set()
    ts._restart_tasks = set()
    ts._release_tasks = set()
    ts._credit_stops = set()
    # As the real server does at its start: an empty credit watch that tells this server when an org stops
    credit_watch.credit_watch.reset(on_stop=ts._stop_spend)
    ts._ttl_stops = set()
    ts._start_stops = set()
    ts._connections = {}
    ts._connection_id = 0
    ts._unauthed_by_ip = {}
    ts._allocated_ports = []
    ts._reserved_ports = set()
    ts._control_expiry = []
    ts._engine_expiry = []
    ts._expiry_gen = 0
    ts._store_instance = None
    ts._config = {}
    ts._launcher = None
    ts._server = MagicMock()
    ts.debug_message = MagicMock()
    ts.broadcast_server_event = AsyncMock()
    return ts


def _pipeline(*, instructions=None, parameters=None, project_id='docBrain', extra=None, name='Doc brain'):
    """A webhook -> prompt pipeline; ``extra`` appends one more component."""
    prompt_config = {} if instructions is None else {'instructions': instructions}
    components = [
        {'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {}},
        {
            'id': 'prompt_1',
            'provider': 'rocketride.prompt',
            'config': prompt_config,
            'input': [{'lane': 'questions', 'from': 'webhook_1'}],
        },
    ]
    if extra:
        components.append(extra)
    pipeline = {'schema': 2, 'project_id': project_id, 'name': name, 'source': 'webhook_1', 'components': components}
    if parameters is not None:
        pipeline['parameters'] = parameters
    return pipeline


async def _start(
    ts,
    pipeline,
    *,
    user='user-a',
    team='team-1',
    org='org-1',
    run_kind='dev',
    owner_kind='',
    deployment=None,
    **arguments,
):
    """
    Start (or attach) a control as ``user``, the way on_execute does.

    ``run_kind='deploy'`` (or a ``deployment``) starts a publication's run
    the way the trusted dispatch does: with its deployment (its owner's
    audience when the test names none), its owner kind (a team by default)
    and the rung its owner answers on: a user-owned one on ``@me``, a
    team-owned one on its team's rung. Any other start is a pipeline the
    caller sent.
    """
    request = {'command': 'execute', 'arguments': {'pipeline': copy.deepcopy(pipeline), **arguments}}
    rung = ''
    if run_kind == 'deploy' or deployment is not None:
        owner_kind = owner_kind or 'team'
        rung = {'user': 'me', 'team': 'team', 'org': 'org'}[owner_kind]
        if deployment is None:
            owner_id = {'user': user, 'team': team, 'org': org}[owner_kind]
            deployment = DeploymentRef(
                org_id=org, team_id=f'={owner_kind}/{owner_id}', project_id=f'acme.{pipeline.get("project_id")}'
            )
    result = await ts.start_task(
        request,
        MagicMock(),
        client_id=user,
        user_id=user,
        team_id=team,
        org_id=org,
        owner_kind=owner_kind,
        developer_id='acme',
        deployment=deployment,
        rung=rung,
    )
    # The token slot carries the control id: the registry key
    return ts._task_control[result['token']]


def _copy(**kwargs):
    """The same shape under another project id: another control of the owner on the same engine."""
    return _pipeline(project_id='docBrainCopy', **kwargs)


def frame_written(on_send: Optional[Callable[[], None]]) -> None:
    """
    A stand-in for ``TaskEngine._send_data`` writes its frame: it calls ``on_send`` there, as the real one does.

    The real data path calls the caller's ``on_send`` once, right before the frame's write; a one-frame request is
    marked sent there, or stopped there by a cancel that came first (``InFlightRequest.sending``, which raises).

    Args:
        on_send: What the caller passed, or None.
    """
    if on_send is not None:
        on_send()


# =============================================================================
# THE ENGINE KEY
# =============================================================================


def test_identical_specs_hash_equal_and_defaults_do_not_matter(catalog):
    """A spec that spells a default out hashes like one that leaves it out."""
    spelled = _pipeline(instructions=['Answer the question.'])
    assert (
        engine_content(_pipeline(), 'webhook_1', component_facts).content_hash
        == engine_content(spelled, 'webhook_1', component_facts).content_hash
    )


def test_the_parameters_map_names_and_order_stay_out_of_the_key(catalog):
    """Per-control values never move the key: parameters, project id, name, component order."""
    base = engine_content(_pipeline(), 'webhook_1', component_facts).content_hash
    reordered = _pipeline()
    reordered['components'].reverse()
    for other in (
        _pipeline(parameters={'tone': 'prompt_1.instructions'}),
        _pipeline(project_id='renamed', name='Another name'),
        reordered,
    ):
        assert engine_content(other, 'webhook_1', component_facts).content_hash == base


def test_one_config_value_apart_is_the_same_shape_and_another_configuration(catalog):
    """Configuration is out of the engine key (plan 7.2) and in the control's identity (plan section 1)."""
    a = engine_content(_pipeline(instructions=['Be brief.']), 'webhook_1', component_facts)
    b = engine_content(_pipeline(instructions=['Be thorough.']), 'webhook_1', component_facts)
    assert a.content_hash == b.content_hash
    assert a.config_by_index != b.config_by_index
    assert task_control.config_hash(a) != task_control.config_hash(b)
    # By stack index (the engine's walk, or the id order without it), the configs resolved
    prompt, webhook = a.index_map.to_index('prompt_1'), a.index_map.to_index('webhook_1')
    assert a.config_by_index[prompt]['instructions'] == ['Be brief.']
    assert a.config_by_index[webhook] == DEFAULTS['rocketride.webhook']
    # The open carries the STORED form (the engine resolves it); the identity hashes the resolved one
    assert (a.stored_by_index[prompt], a.stored_by_index[webhook]) == ({'instructions': ['Be brief.']}, {})
    spelled = engine_content(_pipeline(instructions=['Answer the question.']), 'webhook_1', component_facts)
    assert task_control.config_hash(spelled) == task_control.config_hash(
        engine_content(_pipeline(), 'webhook_1', component_facts)
    )


def test_the_source_and_the_wiring_are_content(catalog):
    """The entry source and the connections enter the key."""
    rewired = _pipeline()
    rewired['components'][1]['input'] = [{'lane': 'text', 'from': 'webhook_1'}]
    base = engine_content(_pipeline(), 'webhook_1', component_facts).content_hash
    assert engine_content(rewired, 'webhook_1', component_facts).content_hash != base
    assert engine_content(_pipeline(), 'prompt_1', component_facts).content_hash != base


def test_a_door_source_shares_and_a_self_driven_source_keeps_its_owner(catalog):
    """The entry source's declared sourceKind decides (plan 4.4): a request source shares by shape; any other drives itself."""
    door = engine_content(_pipeline(), 'webhook_1', component_facts)
    assert door.source_kind == 'request' and not door.self_driven
    assert door.key(owner_id='user-a') == door.key_hash

    # A custom (non-catalog) node shares like a catalog one: nothing certifies
    extra = {'id': 'tool_1', 'provider': 'rocketride.local_tool', 'config': {}}
    assert not engine_content(_pipeline(extra=extra), 'webhook_1', component_facts).self_driven

    # An entry source whose service declares no kind is a scan (a listener's
    # shape): it keeps its owner
    listener = engine_content(_pipeline(), 'prompt_1', component_facts)
    assert listener.source_kind == 'scan' and listener.self_driven
    assert listener.key(owner_id='user-a') == f'{listener.key_hash}:user-a'

    # A component the resolver cannot resolve is an ERROR, never a private key
    # over its raw config (audit 2026-11-12): the start refuses the spec
    unknown = {'id': 'x_1', 'provider': 'rocketride.no_such_node', 'config': {}}
    with pytest.raises(Exception):
        engine_content(_pipeline(extra=unknown), 'webhook_1', component_facts)


def _tool_pipeline(*, instructions=None, project_id='docTool'):
    """A Pipeline Tool -> prompt pipeline: its source is a ``tool`` by classType and a ``request`` source by kind."""
    prompt_config = {} if instructions is None else {'instructions': instructions}
    return {
        'schema': 2,
        'project_id': project_id,
        'name': 'Doc tool',
        'source': 'run',
        'components': [
            {'id': 'run', 'provider': 'rocketride.tool_pipe', 'config': {}},
            {
                'id': 'prompt_1',
                'provider': 'rocketride.prompt',
                'config': prompt_config,
                'input': [{'lane': 'text', 'from': 'run'}],
            },
        ],
    }


@pytest.mark.asyncio
async def test_the_engine_key_and_the_schedule_rule_read_one_kind_for_the_pipeline_tool(catalog):
    """The Pipeline Tool carries no door classType, yet declares ``request``: both rules call it caller-driven."""
    from ai.modules.task.interfaces import schedule_refusal

    # The key: a request source, so its engine is not private to its owner
    content = engine_content(_tool_pipeline(), 'run', component_facts)
    assert content.source_kind == 'request' and not content.self_driven
    assert content.key(owner_id='user-a') == content.key_hash

    # The schedule rule reads the same declaration: a request source takes no schedule
    async def lookup(provider):
        """The catalog's definition, as the schedule rule looks it up."""
        return rocketlib.getServiceDefinition(provider)

    assert 'is a request source' in await schedule_refusal(_tool_pipeline(), 'run', lookup)


def test_the_real_resolver_applies_schema_defaults():
    """Against the engine's own schema, an empty config and its defaults spelled out are one engine."""
    from ai.common.node_config import resolve_node_config

    defaults = resolve_node_config('rocketride.webhook', {}).to_dict()
    empty = {'schema': 2, 'source': 'w', 'components': [{'id': 'w', 'provider': 'rocketride.webhook', 'config': {}}]}
    spelled = {
        'schema': 2,
        'source': 'w',
        'components': [{'id': 'w', 'provider': 'rocketride.webhook', 'config': dict(defaults)}],
    }
    assert (
        engine_content(empty, 'w', component_facts).config_by_index
        == engine_content(spelled, 'w', component_facts).config_by_index
    )


def test_engine_key_is_owner_qualified_only_when_private():
    """The bare shape is every run's that is not private; an isolated or self-driven engine keeps its owner."""
    assert qualified_key('abc', owner_id='user-a') == 'abc'
    assert qualified_key('abc', owner_id='user-a', private=True) == 'abc:user-a'
    assert qualified_key('abc', owner_id='', private=True) == 'abc'


def test_an_isolated_engines_properties_key_it_and_a_shared_key_carries_none():
    """An isolated run's threads, args and payer key its engine; a shared key ignores properties."""
    digest = properties_digest(4, ['--x'])
    assert digest == properties_digest(4, ['--x']) and digest != properties_digest(4, ['--y'])
    assert properties_digest(4, ['--x'], 'org-1') != digest
    assert qualified_key('abc', owner_id='user-a', private=True, properties=digest) == f'abc+{digest}:user-a'
    assert qualified_key('abc', owner_id='user-a', properties=digest) == 'abc'


def test_key_owner_reads_the_owner_a_key_names():
    """A bare key names nobody; a qualified one its owner, whatever precedes it."""
    assert key_owner('abc') == ''
    assert key_owner('abc:user-a') == 'user-a'
    assert key_owner('abc+0123456789ab:team-1') == 'team-1'
    assert key_owner('') == ''


# =============================================================================
# CONTROLS AND HOLDS
# =============================================================================


@pytest.mark.asyncio
async def test_two_users_identical_specs_on_spec_are_two_controls_on_one_engine(catalog, engines):
    """A sent spec shares by shape: a second user's identical spec is a second control on the same shared engine."""
    ts = _server()
    a = await _start(ts, _pipeline(), user='user-a', team='team-a', org='org-a')
    b = await _start(ts, _pipeline(), user='user-b', team='team-b', org='org-b')

    content = engine_content(_pipeline(), 'webhook_1', component_facts).key_hash
    assert a is not b and a.task is b.task and a.task.shared
    assert a.task.engine_key == content
    assert a.task.holds == {a.key, b.key}
    assert a.billing != b.billing
    assert (a.billing.org_id, a.billing.user_id) == ('org-a', 'user-a')
    assert (b.billing.org_id, b.billing.user_id) == ('org-b', 'user-b')


@pytest.mark.asyncio
async def test_a_different_configuration_is_the_same_control_restarted_on_the_same_engine(catalog, engines):
    """One caller, one pipe, two configs: ONE control, its id kept, the new config on the same engine and hold."""
    ts = _server()
    a = await _start(ts, _pipeline(instructions=['Be brief.']), user='user-a')
    engine, brief = a.task, a.config_hash
    b = await _start(ts, _pipeline(instructions=['Be thorough.']), user='user-a')

    assert b is a and len(ts._task_control) == 1
    assert a.task is engine and len(ts._engines) == 1 and engine.holds == {a.key}
    assert a.config_hash != brief and not a.moved
    assert ts._task_control.lookup(a.index_key) == [a]
    assert a.task.engine_key == engine_content(_pipeline(), 'webhook_1', component_facts).key_hash


@pytest.mark.asyncio
async def test_the_same_configuration_reuses_the_control(catalog, engines):
    """The identity is (owner, rung, project_id, hash(resolved config)): a repeated spec call answers with the same id."""
    ts = _server()
    a = await _start(ts, _pipeline(instructions=['Be brief.']), user='user-a')
    again = await _start(ts, _pipeline(instructions=['Be brief.']), user='user-a')

    assert again is a and len(ts._task_control) == 1


@pytest.mark.asyncio
async def test_use_existing_attaches_to_the_live_control_of_the_project_whatever_its_config(catalog, engines):
    """useExisting: the caller's live sent control of that project_id answers, its running spec kept, stamped reused."""
    ts = _server()
    a = await _start(ts, _pipeline(instructions=['Be brief.']), user='user-a')

    request = {'command': 'execute', 'arguments': {'pipeline': _pipeline(instructions=['Other.']), 'useExisting': True}}
    result = await ts.start_task(
        request,
        MagicMock(),
        client_id='user-a',
        user_id='user-a',
        team_id='team-1',
        org_id='org-1',
        developer_id='acme',
    )

    assert (result['token'], result['reused'], result['converged']) == (a.control_id, True, 'none')
    assert len(ts._task_control) == 1 and a.pipeline['components'][1]['config']['instructions'] == ['Be brief.']
    # Without useExisting the differing configuration is put on the same control
    b = await _start(ts, _pipeline(instructions=['Other.']), user='user-a')
    assert b is a and len(ts._task_control) == 1
    assert a.pipeline['components'][1]['config']['instructions'] == ['Other.']


@pytest.mark.asyncio
async def test_specs_differing_only_in_parameters_share_one_engine(catalog, engines):
    """The parameters map is per control: one engine, each control keeps its own map."""
    ts = _server()
    a = await _start(ts, _pipeline(parameters={'tone': 'prompt_1.instructions'}), user='user-a')
    b = await _start(ts, _copy(parameters={}), user='user-a')

    assert a.task is b.task
    assert a.parameters == {'tone': 'prompt_1.instructions'}
    assert b.parameters == {}


@pytest.mark.asyncio
async def test_every_spec_engine_is_shared_by_shape(catalog, engines):
    """A sent run's key is the shape: the owner's runs and another user's share one engine, each on a control of its own."""
    ts = _server()

    mine = await _start(ts, _pipeline(), user='user-a')
    # The owner's second call answers with the same control ...
    again = await _start(ts, _pipeline(), user='user-a')
    # ... and the owner's identically-built copy under another name shares the engine
    copy_of_mine = await _start(ts, _copy(), user='user-a')
    theirs = await _start(ts, _pipeline(), user='user-b')

    content = engine_content(_pipeline(), 'webhook_1', component_facts).key_hash
    assert again is mine
    assert copy_of_mine is not mine and copy_of_mine.task is mine.task
    assert mine.task.engine_key == content
    assert theirs is not mine and theirs.task is mine.task


@pytest.mark.asyncio
async def test_threads_and_args_key_an_engine_of_their_own_only_when_isolated(catalog, engines):
    """A spec call's threads/args apply on an isolated engine of the caller's, which keeps the starter's values."""
    ts = _server()
    custom = await _start(ts, _pipeline(), user='user-a', threads=4, args=['--isolated'])
    stock = await _start(ts, _copy(), user='user-a')
    ignored = await _start(ts, _pipeline(project_id='docBrainArgs'), user='user-a', threads=4, args=['--x'])

    content = engine_content(_pipeline(), 'webhook_1', component_facts).key_hash
    assert custom.task.engine_key == f'{content}+{properties_digest(4, ["--isolated"], "org-1")}:user-a'
    assert custom.task._threads == 4
    assert stock.task is not custom.task and stock.task.engine_key == content
    assert stock.task._threads == CONST_DEFAULT_MAX_THREADS
    # Not isolated: the call's threads and args are not applied, and the run shares the stock engine
    assert ignored.task is stock.task


@pytest.mark.asyncio
@pytest.mark.parametrize('bad_threads', [0, -1, CONST_DEFAULT_MAX_THREADS + 1, 100, True, False, 4.5, '4'])
async def test_threads_out_of_range_refused_before_launch(catalog, engines, bad_threads):
    """An isolated run's invalid thread count is refused with TASK_INVALID_ARGUMENT (field='threads'), no engine started."""
    ts = _server()
    with pytest.raises(TaskError) as excinfo:
        await _start(ts, _pipeline(), user='user-a', threads=bad_threads, args=['--isolated'])
    assert excinfo.value.code == TaskError.INVALID_ARGUMENT
    assert excinfo.value.field == 'threads'
    assert not engines


@pytest.mark.asyncio
async def test_threads_out_of_range_refused_on_restart(catalog, engines):
    """A restart asking for an out-of-range thread count is refused and leaves the running control untouched."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', threads=4, args=['--isolated'])
    engine = control.task
    request = {
        'command': 'restart',
        'arguments': {'token': control.control_id, 'pipeline': _pipeline(), 'threads': 65, 'args': ['--isolated']},
    }
    conn = MagicMock(_account_info=_account('user-a'))
    with pytest.raises(TaskError) as excinfo:
        await ts.restart_task(request, conn)
    assert excinfo.value.code == TaskError.INVALID_ARGUMENT
    assert excinfo.value.field == 'threads'
    assert control.task is engine and engine._threads == 4


# =============================================================================
# SHARED ENGINES ON THE PUBLISHED RUNGS (C.25)
# =============================================================================


async def _publish(ts, pipeline, *, user, rung='public', team='team-1', org='org-1', **arguments):
    """Start (or attach) ``user``'s own control on a published rung, the way the trusted dispatch does."""
    request = {'command': 'execute', 'arguments': {'pipeline': copy.deepcopy(pipeline), **arguments}}
    result = await ts.start_task(
        request,
        MagicMock(),
        client_id=user,
        user_id=user,
        team_id=team,
        org_id=org,
        owner_kind='user',
        rung=rung,
        developer_id='acme',
        deployment=DeploymentRef(org_id=org, team_id=f'=user/{user}', project_id=pipeline['project_id']),
        caller_id=user,
    )
    return ts._task_control[result['token']]


@pytest.mark.asyncio
async def test_two_users_configs_of_one_published_shape_share_one_engine(catalog, engines):
    """C.25 exit: two users' different configurations of one published shape are ONE engine and two controls."""
    ts = _server()
    a = await _publish(ts, _pipeline(instructions=['Be brief.']), user='user-a', org='org-a')
    b = await _publish(ts, _pipeline(instructions=['Be thorough.']), user='user-b', org='org-b')

    content = engine_content(_pipeline(), 'webhook_1', component_facts).key_hash
    assert a is not b and a.task is b.task and len(ts._engines) == 1
    assert a.task.engine_key == content and a.task.shared
    assert a.task.holds == {a.key, b.key}
    # Each control carries its own configuration to the engine on its open
    assert {'instructions': ['Be brief.']} in a.caller_config()
    assert {'instructions': ['Be thorough.']} in b.caller_config()
    assert all(component['config'] == {} for component in a.task._pipeline['components'])
    # Attribution rides each control: two controls on one engine bill two accounts
    assert (a.billing.org_id, a.billing.user_id) == ('org-a', 'user-a')
    assert (b.billing.org_id, b.billing.user_id) == ('org-b', 'user-b')

    # @me shares the same way; the owner's identical sent spec of the shape is answered by their own control
    # on @me (one control per caller and pipe), on the same engine
    mine = await _publish(ts, _pipeline(), user='user-a', rung='me')
    sent = await _start(ts, _pipeline(), user='user-a')
    assert mine.task is a.task
    assert sent is mine and sent.task is a.task


@pytest.mark.asyncio
async def test_a_pipeline_tool_source_shares_one_engine_on_a_published_rung(catalog, engines):
    """A request source by its declared kind: two users of one published Pipeline Tool shape hold one shared engine."""
    # Two users of two orgs, each with a configuration of their own, on the public rung
    ts = _server()
    a = await _publish(ts, _tool_pipeline(instructions=['Be brief.']), user='user-a', org='org-a')
    b = await _publish(ts, _tool_pipeline(instructions=['Be thorough.']), user='user-b', org='org-b')

    content = engine_content(_tool_pipeline(), 'run', component_facts).key_hash
    assert a is not b and a.task is b.task and len(ts._engines) == 1
    assert a.task.engine_key == content and a.task.shared and not a.task.self_driven


@pytest.mark.asyncio
async def test_a_self_driven_source_keeps_its_owner_on_every_rung(catalog, engines):
    """A listener's shape (its source declares no request kind) runs one listener per owner: owner-qualified everywhere."""
    ts = _server()
    a = await _publish(ts, _pipeline(), user='user-a', source='prompt_1')
    b = await _publish(ts, _pipeline(), user='user-b', source='prompt_1')

    content = engine_content(_pipeline(), 'prompt_1', component_facts).key_hash
    assert a.task is not b.task
    # The owner, and the one control the engine serves (its 32 hex), qualify the key
    assert a.task.engine_key == f'{content}~{a.control_id.rpartition("/")[2]}:user-a'
    assert b.task.engine_key == f'{content}~{b.control_id.rpartition("/")[2]}:user-b'
    assert (key_owner(a.task.engine_key), key_owner(b.task.engine_key)) == ('user-a', 'user-b')
    assert not a.task.shared and a.task.client_id == 'user-a'


@pytest.mark.asyncio
async def test_one_owners_two_self_driven_controls_of_one_shape_get_two_engines(catalog, engines):
    """Two scans (or listeners) of one owner with the same shape never share an engine (R199).

    A self-driven source's engine serves exactly one control: engine-level work (a scan's file
    store, a listener's own loop) is answered only on an engine one control holds, so two of one
    owner's controls of the same shape (another project id, another config) must not meet on one.
    """
    ts = _server()
    a = await _publish(ts, _pipeline(project_id='scanOne'), user='user-a', source='prompt_1')
    b = await _publish(ts, _pipeline(project_id='scanTwo'), user='user-a', source='prompt_1')

    assert a is not b and a.task is not b.task
    assert a.task.engine_key != b.task.engine_key
    assert key_owner(a.task.engine_key) == key_owner(b.task.engine_key) == 'user-a'


def test_a_request_source_shares_by_shape_whatever_the_control():
    """Only a self-driven source's key carries its control; a request source's controls share one engine."""
    door = engine_content(_pipeline(), 'webhook_1', component_facts)
    first = door.key(owner_id='user-a', control_id='=control/' + 'a' * 32)
    second = door.key(owner_id='user-a', control_id='=control/' + 'b' * 32)
    assert first == second == door.key_hash

    listener = engine_content(_pipeline(), 'prompt_1', component_facts)
    keyed = listener.key(owner_id='user-a', control_id='=control/' + 'a' * 32)
    assert keyed == f'{listener.key_hash}~{"a" * 32}:user-a' and key_owner(keyed) == 'user-a'


def _db_pipeline(scope='org', target='', project_id='docDb'):
    """A webhook -> RocketRide cloud SQL pipeline."""
    pipeline = _pipeline(project_id=project_id)
    config = {'scope': scope, **({'target': target} if target else {})}
    pipeline['components'].append(
        {
            'id': 'sql_1',
            'provider': 'rocketride.rocketride_sql',
            'config': config,
            'input': [{'lane': 'text', 'from': 'webhook_1'}],
        }
    )
    return pipeline


@pytest.fixture
def db_account(monkeypatch):
    """Every database question anything asks the account, recorded: R7 asks none outside a handle's open (§7.5)."""
    import ai.account

    asked: List[tuple] = []

    async def authorize(*args, **kwargs):
        asked.append((args, kwargs))
        return SimpleNamespace(allowed=False, reason='no database is authorized outside a handle', owner_id='')

    monkeypatch.setattr(ai.account.account, 'authorize_db_target', authorize, raising=False)
    monkeypatch.setattr(ai.account.account, 'authorize_door_target', authorize, raising=False)
    return asked


@pytest.mark.asyncio
async def test_a_cloud_database_shape_takes_the_bare_key_of_its_rung(catalog, engines, db_account):
    """R7 §7.5: the engine holds no DSN, so a database shape shares like any other: two callers, one engine."""
    ts = _server()
    a = await _publish(ts, _db_pipeline(), user='user-a', org='org-a')
    b = await _publish(ts, _db_pipeline(), user='user-b', org='org-b')

    content = engine_content(_db_pipeline(), 'webhook_1', component_facts).key_hash
    assert a is not b and a.task is b.task and len(ts._engines) == 1
    assert a.task.engine_key == content and a.task.shared
    assert a.task.holds == {a.key, b.key}
    # Neither control nor the engine's start asked the account about a database
    assert db_account == []


@pytest.mark.asyncio
async def test_control_reuse_compares_no_databases_and_asks_nothing(catalog, engines, db_account):
    """A control handed to a caller who reuses it is not compared on databases, nor asked about them again."""
    ts = _server()
    running = await _start(ts, _db_pipeline(), user='user-a', org='org-1')

    # The same spec under another org, and another spec with useExisting: the caller gets the running control
    again = await _start(ts, _db_pipeline(), user='user-a', org='org-2')
    reused = await _start(ts, _pipeline(project_id='docDb'), user='user-a', useExisting=True)

    assert again is running and reused is running and len(ts._task_control) == 1
    assert db_account == []
    assert not hasattr(running, 'db_approved') and not hasattr(running.task, 'db_approved')


@pytest.mark.asyncio
async def test_a_control_removed_during_its_restart_takes_no_hold(catalog, engines, clock, monkeypatch):
    """remove_task while the wake waits: the restart aborts and the removed control holds nothing."""
    ts = _server()
    control = await _start(ts, _db_pipeline(), user='user-a', ttl=3600)
    await _idle_out(ts, clock)
    assert control.dormant
    original = ts.settle_drains

    async def settle_then_remove(target):
        await original(target)
        ts._task_control.pop(target.key, None)

    monkeypatch.setattr(ts, 'settle_drains', settle_then_remove)
    with pytest.raises(TaskError) as removed:
        await ts.ensure_engine(control)
    assert removed.value.code == TaskError.ENGINE_UNAVAILABLE
    assert all(control.key not in engine.holds for engine in ts._engines.values())


@pytest.mark.asyncio
async def test_a_dormant_control_rejoins_without_a_database_question(catalog, engines, db_account, clock):
    """No engine start asks the account about databases: a refusing account does not stop the wake (R7 §7.5)."""
    ts = _server()
    control = await _start(ts, _db_pipeline(), user='user-a', ttl=3600)
    stopped = control.task
    await _idle_out(ts, clock)
    assert control.dormant

    engine = await ts.ensure_engine(control)

    assert engine is not stopped and control.task is engine and not control.dormant
    assert db_account == []


@pytest.mark.asyncio
async def test_a_shared_engine_carries_no_user_identity_and_no_user_env(catalog, engines, monkeypatch, tmp_path):
    """Plan 7.2: a shared engine starts as nobody, from the shape alone; its file's env section is empty."""
    monkeypatch.setattr(task_engine, 'CONST_TASK_DATA_PATH', str(tmp_path))
    ts = _server()
    spec = _pipeline(instructions=['Be brief.'], parameters={'tone': 'prompt_1.instructions'})
    control = await _publish(ts, spec, user='user-a', pipelineTraceLevel='full')
    engine = control.task

    assert engine.shared
    assert (engine.client_id, engine.team_id, engine.org_id, engine.address, engine.project_id) == ('', '', '', '', '')
    assert 'user-a' not in engine.id and control.address not in engine.id
    assert engine._pipelineTraceLevel == 'none' and engine._launch_args == {'args': []}

    task = engine._build_task(engine._pipeline)
    written = task['config']['pipeline']
    assert task['config']['env'] == {}
    assert 'identity' not in task and 'storage' not in task
    assert written['project_id'] == '' and written['name'] is None and written['parameters'] == {}
    assert all(component['config'] == {} for component in written['components'])
    assert 'docBrain' not in str(task) and 'Be brief.' not in str(task)

    # Its own usage names nobody and writes no remainder debit (plan 15 item 21)
    identity = engine._metrics_identity()
    assert (identity['client_id'], identity['team_id'], identity['org_id']) == ('', '', '')
    assert identity['debit_remainder'] is False

    # The control carries its own config to the engine on its open
    assert control.task is engine and control.address == 'acme.docBrain.webhook_1'


@pytest.mark.asyncio
async def test_a_shared_engines_credit_check_asks_the_callers_org_and_refuses_no_caller(
    catalog, engines, monkeypatch, clock
):
    """The paying unit is the org of the binding's control, a caller's own; work with no binding on a shared engine has nobody to pay.

    The old expectation was wrong: it asked the credit of whatever org a
    caller with no binding named. The binding is now a real one, admitted
    for user-b's control on the engine user-a published (R525).
    """
    import ai.account
    from ai.account.models import AccountInfo

    ts = _server()
    engine = (await _publish(ts, _pipeline(), user='user-a', org='org-a')).task
    b = await _publish(ts, _pipeline(project_id='docBeta'), user='user-b', org='org-b')
    assert b.task is engine and b.orgId == 'org-b'
    # Asked from here on: each start above asked its own org already, and both orgs have come due since
    clock.advance(CONST_SPEND_ALLOW_MAX_SECONDS)
    check = AsyncMock(return_value=None)
    monkeypatch.setattr(ai.account.account, 'check_spend', check, raising=False)
    caller = AccountInfo(userId='user-b', organization={'id': 'org-b', 'name': '', 'permissions': [], 'teams': []})
    engine.admit_binding('d' * 32, b.key, caller)

    answered = await task_engine._check_spend(
        engine, {'caller': {'orgId': 'org-b', 'userId': 'user-b', 'correlationId': 'd' * 32}}, None
    )
    assert answered.body['refusal'] is None
    check.assert_awaited_once_with('org-b')

    for arguments in ({}, {'caller': {'orgId': 'org-b', 'userId': 'user-b'}}):
        refused = await task_engine._check_spend(engine, arguments, None)
        assert refused.body == {'refusal': task_engine.CONST_NO_PAYING_UNIT}
    assert check.await_count == 1


@pytest.mark.asyncio
async def test_a_shared_engines_lifecycle_events_name_each_holder_never_another(catalog, engines):
    """A shared engine's task events reach every holder, each copy naming that holder's own address and project."""
    ts = _server()
    a = await _publish(ts, _pipeline(name='Alpha'), user='user-a')
    b = await _publish(ts, _pipeline(project_id='docBeta', name='Beta'), user='user-b')
    engine = a.task
    assert engine is b.task
    ts.broadcast_task_event = AsyncMock()
    engine._run_log_failed = set(engine.holds)

    event = engine.build_event('apaevt_task', body={'action': 'begin', 'name': 'x', 'projectId': ''}, id=engine.id)
    await engine._forward_task_event(EVENT_TYPE.TASK, event)

    sent = {c.kwargs['key']: c.kwargs['event'] for c in ts.broadcast_task_event.await_args_list}
    assert set(sent) == {a.key, b.key}
    assert (sent[a.key]['body']['__id'], sent[a.key]['body']['projectId'], sent[a.key]['body']['name']) == (
        a.id,
        'docBrain',
        'Alpha',
    )
    assert (sent[b.key]['body']['__id'], sent[b.key]['body']['projectId'], sent[b.key]['body']['name']) == (
        b.id,
        'docBeta',
        'Beta',
    )


@pytest.mark.asyncio
async def test_a_private_engines_end_names_each_holders_own_run_never_its_starters(catalog, engines):
    """Two isolated runs of one owner under two project ids hold one private engine: each end names its own run."""
    ts = _server()
    a = await _start(ts, _pipeline(name='Alpha'), args=['--isolated'])
    b = await _start(ts, _copy(name='Beta'), args=['--isolated'])
    engine = a.task
    assert engine is b.task and not engine.shared
    ts.broadcast_task_event = AsyncMock()
    engine._run_log_failed = set(engine.holds)

    # The engine's own end, as its teardown builds it: its id and project are its starter's
    event = engine.build_event(
        'apaevt_task',
        body={'action': 'end', 'name': engine._status.name, 'projectId': engine.project_id, 'source': engine.source},
        id=engine.id,
    )
    await engine._forward_task_event(EVENT_TYPE.TASK, event)

    sent = {c.kwargs['key']: c.kwargs['event']['body'] for c in ts.broadcast_task_event.await_args_list}
    assert set(sent) == {a.key, b.key}
    for control, name in ((a, 'Alpha'), (b, 'Beta')):
        body = sent[control.key]
        assert (body['__id'], body['projectId'], body['project_id'], body['name']) == (
            control.id,
            control.project_id,
            control.project_id,
            name,
        )


@pytest.mark.asyncio
async def test_task_list_rows_of_a_shared_engine_show_each_control_its_own_status(catalog, engines):
    """The dashboard and task-list rows read the control's projection, never the shared engine's totals."""
    from ai.modules.task.commands.cmd_misc import MiscCommands

    ts = _server()
    a = await _publish(ts, _pipeline(name='Alpha'), user='user-a')
    b = await _publish(ts, _pipeline(project_id='docBeta', name='Beta'), user='user-b')
    engine = a.task
    engine._status.completedCount = 99
    engine._status.rateCount = 7
    engine._status.status = 'Processing the-other-callers-file.pdf'
    a.stats = task_control.ControlStats(totalCount=3, completedCount=2, failedCount=1)

    rows = {row['id']: row for row in MiscCommands._build_task_rows(MagicMock(), [a, b], time.time())}

    assert (rows[a.id]['completedCount'], rows[a.id]['totalCount'], rows[a.id]['name']) == (2, 3, 'Alpha')
    assert (rows[b.id]['completedCount'], rows[b.id]['name']) == (0, 'Beta')
    assert all(row['rateCount'] == 0 and not row['status'] for row in rows.values())
    assert all(row['engineState'] == 'running' for row in rows.values())


@pytest.mark.asyncio
async def test_concurrent_starters_of_one_key_start_one_engine(catalog, monkeypatch):
    """Concurrent starters serialize on the key's start lock; the losers attach to the winner."""
    created = []

    async def slow_start(self):
        created.append(self)
        await asyncio.sleep(0.01)

    monkeypatch.setattr(TaskEngine, 'start_task', slow_start)
    ts = _server()

    controls = await asyncio.gather(*(_start(ts, _pipeline(project_id=f'pipe{n}'), user='user-a') for n in range(5)))

    assert len(created) == 1
    assert {id(c.task) for c in controls} == {id(created[0])}
    assert len(created[0].holds) == 5
    assert ts._engines.starting == frozenset()


@pytest.mark.asyncio
async def test_stop_on_dev_releases_only_that_hold(catalog, engines):
    """Terminate is a release: the engine keeps serving the other holder."""
    ts = _server()
    a = await _start(ts, _pipeline(), user='user-a')
    b = await _start(ts, _copy(), user='user-a')

    await ts.stop_task(a.key)

    assert a.key not in ts._task_control
    assert ts._task_control[b.key] is b
    assert b.task.holds == {b.key}
    assert engines == []
    assert ts._engines[b.task.engine_key] is b.task


@pytest.mark.asyncio
async def test_stop_on_the_last_hold_stops_the_engine(catalog, engines):
    """The last hold's Stop takes the engine with it, and a sent run's control is gone."""
    ts = _server()
    a = await _start(ts, _pipeline(), user='user-a')
    engine = a.task

    await ts.stop_task(a.key)

    assert engines == [(engine, 'user')]
    assert ts._task_control == {}
    assert ts._engines == {}


@pytest.mark.asyncio
async def test_the_last_control_dropping_stops_the_engine_at_once(catalog, engines, clock):
    """No linger: when the last control goes, by terminate or by its own ttl, the engine stops with it."""
    ts = _server()
    long_lived = await _start(ts, _pipeline(), user='user-a', ttl=600)
    short_lived = await _start(ts, _copy(), user='user-a', ttl=60)
    engine = long_lived.task

    # The long-ttl holder leaves first; the engine serves the other
    await ts.stop_task(long_lived.key)
    assert engines == [] and engine.holds == {short_lived.key}

    # The short hold lapses at 60s: it was the last, so the engine stops now
    # (the ended control is the cleanup pass's to remove)
    clock.advance(60)
    await ts._ttl_cycle()
    assert list(ts._task_control) == [short_lived.key] and not short_lived.live
    assert engines == [(engine, 'ttl')]
    assert ts._engines == {}


@pytest.mark.asyncio
async def test_an_inactive_engine_stops_while_a_long_ttl_control_survives(catalog, engines, clock):
    """The engine stops on its own inactivity timer; the control that holds it stays, dormant."""
    ts = _server()
    patient = await _start(ts, _pipeline(), user='user-a', ttl=24 * 3600)
    engine = patient.task

    # One second short of the timer nothing happens
    clock.advance(CONST_ENGINE_IDLE_TTL - 1)
    await ts._ttl_cycle()
    assert engines == []
    assert patient.engine_state == 'running'

    # At the timer the engine stops; the control is still the caller's
    clock.advance(1)
    await ts._ttl_cycle()
    assert engines == [(engine, 'ttl')]
    assert ts._engines == {}
    assert ts._task_control[patient.key] is patient
    assert patient.task is engine and patient.dormant
    assert patient.engine_state == 'stopped'

    # A dormant control still ages on its own ttl, then goes without a second stop
    clock.advance(24 * 3600)
    await ts._ttl_cycle()
    assert patient.key not in ts._task_control
    assert engines == [(engine, 'ttl')]


@pytest.mark.asyncio
async def test_an_engine_whose_deadline_rounds_to_the_pass_stops(catalog, engines, clock, monkeypatch):
    """At the timer an engine stops even when its idle time rounds to just under it; never re-pushed for ever."""
    # Its + CONST_ENGINE_IDLE_TTL rounds down to the float below: the pass reads 899.9999999997672 s idle
    clock.now = 2096361.4739867852
    ts = _server()
    patient = await _start(ts, _pipeline(), user='user-a', ttl=24 * 3600)
    engine = patient.task
    clock.advance(CONST_ENGINE_IDLE_TTL)
    assert engine.idle_seconds() < CONST_ENGINE_IDLE_TTL
    _bound_ttl_pushes(monkeypatch)

    await ts._ttl_cycle()

    assert engines == [(engine, 'ttl')]
    assert patient.dormant


@pytest.mark.asyncio
async def test_a_start_longer_than_the_ttl_keeps_its_run_and_ages_from_when_it_runs(
    catalog, engines, clock, monkeypatch
):
    """The idle ttl never stops a control while its engine starts; once the start settles, its clock runs from then."""
    ts = _server()

    async def starting(self):
        # The subprocess is launched but has not reported its service up yet
        self.state = EngineState.STARTING

    async def confirmed_late(self, *, start=False):
        # Two ttls and a half go by before the engine confirms running, with a TTL pass at each ttl
        for step in (10, 10):
            clock.advance(step)
            await ts._ttl_cycle()
            assert len(ts._task_control) == 1, 'the starting control was released by its idle ttl'
        clock.advance(5)
        self._confirm_running()

    monkeypatch.setattr(TaskEngine, 'start_task', starting)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', confirmed_late)
    request = {'command': 'execute', 'arguments': {'pipeline': _pipeline(), 'ttl': 10}}
    result = await ts.start_task(
        request,
        MagicMock(),
        wait_for_running=True,
        client_id='user-a',
        user_id='user-a',
        team_id='team-1',
        org_id='org-1',
        developer_id='acme',
    )
    control = ts._task_control[result['token']]
    assert control.engine_state == 'running' and engines == []

    # Its idle time counts from the moment the start settled, not from its registration
    clock.advance(5)
    await ts._ttl_cycle()
    assert ts._task_control.get(control.key) is control
    clock.advance(5)
    await ts._ttl_cycle()
    await asyncio.gather(*ts._ttl_stops)
    assert engines == [(control.task, 'ttl')] and not control.live


@pytest.mark.asyncio
async def test_a_start_that_joins_a_running_engine_keeps_its_run_while_it_announces_the_join(
    catalog, engines, clock, monkeypatch
):
    """A short-ttl start joins the engine another holder runs: a TTL pass while its begin is sent never releases it,
    the token it returns names a registered control, and its idle clock runs from when the join settled.
    """
    ts = _server()
    first = await _start(ts, _pipeline(), user='user-a', ttl=24 * 3600)
    announce = ts._announce_joined

    async def announced_late(control, engine):
        # Two ttls go by while the begin is sent, with a TTL pass at each
        for _ in range(2):
            clock.advance(10)
            await ts._ttl_cycle()
            await asyncio.gather(*ts._ttl_stops)
        await announce(control, engine)

    monkeypatch.setattr(ts, '_announce_joined', announced_late)
    request = {'command': 'execute', 'arguments': {'pipeline': _copy(), 'ttl': 10}}
    result = await ts.start_task(
        request,
        MagicMock(),
        client_id='user-a',
        user_id='user-a',
        team_id='team-1',
        org_id='org-1',
        developer_id='acme',
    )
    joined = ts._task_control.get(result['token'])
    assert joined is not None, 'the joining control was released by its idle ttl'
    assert joined.task is first.task and engines == []

    # Its idle time counts from the moment the join settled, not from its registration
    clock.advance(5)
    await ts._ttl_cycle()
    assert ts._task_control.get(joined.key) is joined
    clock.advance(5)
    await ts._ttl_cycle()
    await asyncio.gather(*ts._ttl_stops)
    assert ts._task_control.get(joined.key) is None and ts._task_control.get(first.key) is first


@pytest.mark.asyncio
async def test_activity_through_any_holder_keeps_the_engine_running(catalog, engines, clock):
    """Any request through any hold restarts the engine's timer; the deadline moves with it."""
    ts = _server()
    a = await _start(ts, _pipeline(), user='user-a', ttl=24 * 3600)
    b = await _start(ts, _copy(), user='user-a', ttl=24 * 3600)
    engine = a.task

    # b is active at 600s: at the first deadline the engine is re-pushed
    clock.advance(600)
    b.touch()
    clock.advance(CONST_ENGINE_IDLE_TTL - 600)
    await ts._ttl_cycle()
    assert engines == []
    ((deadline, _, _),) = ts._engine_expiry
    assert deadline == 1000.0 + 600 + CONST_ENGINE_IDLE_TTL

    clock.advance(600)
    await ts._ttl_cycle()
    assert engines == [(engine, 'ttl')]
    assert a.dormant and b.dormant


@pytest.mark.asyncio
async def test_a_request_in_flight_keeps_the_engine_past_its_timer(catalog, engines, clock):
    """A request that runs longer than the engine's timer, with nothing else happening, is never cut off by its stop."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=24 * 3600)
    engine = control.task

    # A request starts and runs past the timer: the engine is looked at again one timer later
    control.begin_request()
    clock.advance(CONST_ENGINE_IDLE_TTL)
    await ts._ttl_cycle()
    assert engines == [] and engine.is_live

    # It ends: the engine's timer runs from its end
    control.end_request()
    clock.advance(CONST_ENGINE_IDLE_TTL)
    await ts._ttl_cycle()
    assert engines == [(engine, 'ttl')]


@pytest.mark.asyncio
async def test_a_release_cancelled_part_way_still_releases_every_other_hold(catalog, engines):
    """Each hold is released in order whatever the one before raised; the first interruption is raised after them."""
    # A control holding its engine and draining another, and releases that record what they are given
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a')
    other = SimpleNamespace(name='drained')
    control.draining = [task_control.Drain(engine=other, global_key='k')]
    released = []

    async def release_hold(engine, releasing, reason):
        """Record each release; the first one is cancelled while its engine stops."""
        released.append(engine)
        if len(released) == 1:
            raise asyncio.CancelledError()

    ts.release_hold = release_hold
    with pytest.raises(asyncio.CancelledError):
        await ts.release_holds(control, 'user')

    assert released == [control.task, other]


@pytest.mark.asyncio
async def test_settling_drains_skips_one_a_rejoin_removed_while_another_was_released(catalog, engines):
    """A drain a rejoin took back during an earlier release's await is the control's hold now: never released."""
    # A control draining two engines that have nothing open, and releases that record what they are given
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a')
    first = SimpleNamespace(is_live=False, bindings_of=lambda key: 0)
    second = SimpleNamespace(is_live=False, bindings_of=lambda key: 0)
    control.draining = [
        task_control.Drain(engine=first, global_key='k'),
        task_control.Drain(engine=second, global_key='k'),
    ]
    released = []

    async def release_hold(engine, releasing, reason):
        """Release the first; a rejoin takes the second back while it awaits."""
        released.append(engine)
        releasing.draining = [drain for drain in releasing.draining if drain.engine is not engine]
        releasing.draining = [drain for drain in releasing.draining if drain.engine is not second]

    ts.release_hold = release_hold
    await ts.settle_drains(control)

    assert released == [first]


@pytest.mark.asyncio
async def test_a_zero_ttl_holder_keeps_the_engine_from_aging(catalog, engines, clock):
    """A ttl-0 holder (a listener) is never scheduled, and the engine it holds does not age."""
    ts = _server()
    forever = await _start(ts, _pipeline(), user='user-a', ttl=0)
    other = await _start(ts, _copy(), user='user-a', ttl=24 * 3600)
    engine = forever.task

    for _ in range(100):
        clock.advance(60)
        await ts._ttl_cycle()
    assert ts._control_expiry and all(key != forever.key for _, _, key in ts._control_expiry)
    assert not engine.ages
    assert ts._task_control[forever.key] is forever
    assert engines == []

    # Once the listener goes, the engine ages again from its last activity
    await ts.stop_task(forever.key)
    assert engine.ages and engines == []
    clock.advance(CONST_ENGINE_IDLE_TTL)
    await ts._ttl_cycle()
    assert engines == [(engine, 'ttl')]
    assert other.dormant


@pytest.mark.asyncio
async def test_a_busy_holder_never_keeps_an_idle_holder_alive(catalog, engines, clock):
    """Idle time is per control: the idle holder lapses on its own ttl while the busy one stays."""
    ts = _server()
    idle = await _start(ts, _pipeline(), user='user-a', ttl=120)
    busy = await _start(ts, _copy(), user='user-a', ttl=60)
    assert idle.task is busy.task

    # The busy holder sends a request every 30s; the idle one sends none
    for _ in range(3):
        clock.advance(30)
        busy.touch()
        await ts._ttl_cycle()
    assert idle.key in ts._task_control

    clock.advance(30)
    busy.touch()
    await ts._ttl_cycle()

    # The idle hold is released at its own 120s; the busy one and the engine stay
    assert idle.key not in ts._task_control
    assert ts._task_control[busy.key] is busy
    assert busy.task.holds == {busy.key}
    assert engines == []


@pytest.mark.asyncio
async def test_a_busy_engine_outlives_a_patient_holder_and_stops_with_the_last(catalog, engines, clock):
    """A holder lapses on its own clock while the engine is busy; the engine stops with the last hold."""
    ts = _server()
    patient = await _start(ts, _pipeline(), user='user-a', ttl=600)
    busy = await _start(ts, _copy(), user='user-a', ttl=60)
    engine = busy.task

    # Busy for 1000s: the patient holder lapses at 600 on its own clock
    for _ in range(20):
        clock.advance(50)
        busy.touch()
        await ts._ttl_cycle()
    assert patient.key not in ts._task_control
    assert engines == []

    # The busy holder goes quiet and lapses at 60s: the last hold, the engine stops
    # (the ended control is the cleanup pass's to remove)
    clock.advance(60)
    await ts._ttl_cycle()
    assert list(ts._task_control) == [busy.key] and not busy.live
    assert engines == [(engine, 'ttl')]


@pytest.mark.asyncio
async def test_every_running_engine_is_scheduled_once(catalog, engines, clock):
    """The engine-expiry heap holds one entry per running engine; a stopped engine's entry is stale."""
    ts = _server()
    only = await _start(ts, _pipeline(), user='user-a', ttl=60)
    engine = only.task
    assert [entry[2]() for entry in ts._engine_expiry] == [engine]

    clock.advance(60)
    await ts._ttl_cycle()
    assert not only.live
    assert engines == [(engine, 'ttl')]

    # The stale entry pops and is dropped without a second stop
    clock.advance(CONST_ENGINE_IDLE_TTL)
    await ts._ttl_cycle()
    assert ts._engine_expiry == []
    assert engines == [(engine, 'ttl')]


@pytest.mark.asyncio
async def test_a_control_and_its_engine_due_in_one_pass_stop_once_as_the_controls(catalog, engines, clock, monkeypatch):
    """The control's stop runs as its own task, yet the engine check after it sees the engine stopping.

    Stopped again as inactive, the engine would be marked dormant, and a control that expired would wake it.
    The stop holds the engine stopping until the gate opens, as a real stop does while its process ends.
    """
    gate = asyncio.Event()

    async def held_stop(self, reason='user', graceful=False):
        engines.append((self, reason))
        self._stop_reason = reason
        self.state = EngineState.STOPPING
        await gate.wait()
        self.state = EngineState.STOPPED
        self._status.state = 6  # CANCELLED

    monkeypatch.setattr(TaskEngine, 'stop_task', held_stop)
    ts = _server()
    only = await _start(ts, _pipeline(), user='user-a', ttl=CONST_ENGINE_IDLE_TTL)
    engine = only.task

    clock.advance(CONST_ENGINE_IDLE_TTL)
    assert await ts._ttl_cycle() == 2
    # The engine check met the control's stop under way
    assert len(ts._ttl_stops) == 1 and engines == [(engine, 'ttl')] and engine.dormant_reason is None

    gate.set()
    await asyncio.gather(*list(ts._ttl_stops))

    assert engines == [(engine, 'ttl')]
    assert engine.dormant_reason is None
    assert not only.live and not only.dormant


@pytest.mark.asyncio
async def test_a_zero_ttl_holder_outlives_a_lapsing_sibling(catalog, engines, clock):
    """A ttl-0 control never expires by idle, even beside a holder that does."""
    ts = _server()
    forever = await _start(ts, _pipeline(), user='user-a', ttl=0)
    brief = await _start(ts, _copy(), user='user-a', ttl=60)

    clock.advance(60_000)
    await ts._ttl_cycle()

    assert brief.key not in ts._task_control
    assert ts._task_control[forever.key] is forever
    assert forever.task.holds == {forever.key}
    assert engines == []


async def _rail_run(ts, *, trigger: str, ttl: int, source: str = 'prompt_1', wait: bool = False):
    """
    A team publication's run with no caller, started the way the trusted dispatch starts it.

    Args:
        ts: The server.
        trigger: ``schedule`` or ``manual`` (run-now) for the deploy rail;
            ``submit`` for a name call.
        ttl: The run window in seconds (0: none).
        source: The entry source: ``prompt_1`` drives itself in the small
            catalog, ``webhook_1`` is a request source.
        wait: Wait for the start, as the trusted dispatch's execute does.

    Returns:
        The started control.
    """
    # The team owns the run and nobody calls it; the window rides the ttl
    request = {'command': 'execute', 'arguments': {'pipeline': _pipeline(), 'source': source, 'ttl': ttl}}
    result = await ts.start_task(
        request,
        MagicMock(),
        wait_for_running=wait,
        client_id='',
        user_id='',
        team_id='team-1',
        org_id='org-1',
        owner_kind='team',
        rung='team',
        developer_id='acme',
        deployment=DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='docBrain'),
        trigger=trigger,
        caller_id='',
    )
    return ts._task_control[result['token']]


async def _finished(self):
    """An engine start whose run completed cleanly before any poll saw it running: a scan of a small folder."""
    # The run is over by the time the start returns, exit code 0
    self.state = EngineState.STOPPED
    self._status.state = TASK_STATE.COMPLETED.value
    self._status.exitCode = 0


async def _failed(self):
    """An engine start whose run failed before any poll saw it running."""
    # A non-zero exit reads CANCELLED, with its message
    self.state = EngineState.FAILED
    self._status.state = TASK_STATE.CANCELLED.value
    self._status.exitCode = 1
    self._status.exitMessage = 'the folder could not be read'


@pytest.mark.asyncio
@pytest.mark.parametrize('trigger', ['schedule', 'manual'])
async def test_a_scan_that_finished_before_the_first_poll_is_a_start_that_succeeded(
    catalog, engines, trigger, monkeypatch
):
    """A scheduled fire or a run-now of a source that runs by itself answers with its control, not a failure."""
    monkeypatch.setattr(TaskEngine, 'start_task', _finished)
    ts = _server()

    run = await _rail_run(ts, trigger=trigger, ttl=0, wait=True)

    assert ts._task_control[run.key] is run and run.task.self_driven
    assert run.task.get_status().state == TASK_STATE.COMPLETED.value


@pytest.mark.asyncio
async def test_a_request_source_that_completed_before_running_still_fails_its_start(catalog, engines, monkeypatch):
    """A request source that ends before it could take data never served anything: TASK_COMPLETED, nothing kept."""
    monkeypatch.setattr(TaskEngine, 'start_task', _finished)
    ts = _server()

    with pytest.raises(TaskError) as err:
        await _rail_run(ts, trigger='submit', ttl=0, source='webhook_1', wait=True)

    assert err.value.code == TaskError.COMPLETED and dict(ts._task_control) == {}


@pytest.mark.asyncio
async def test_a_scan_that_failed_before_the_first_poll_reports_its_failure(catalog, engines, monkeypatch):
    """A failed run is no start, whatever its source: the failure and its message reach the caller."""
    monkeypatch.setattr(TaskEngine, 'start_task', _failed)
    ts = _server()

    with pytest.raises(TaskError) as err:
        await _rail_run(ts, trigger='schedule', ttl=0, wait=True)

    assert (err.value.code, str(err.value)) == (TaskError.STOPPED, 'the folder could not be read')
    assert dict(ts._task_control) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize('trigger', ['schedule', 'manual'])
async def test_a_windowed_deploy_rail_run_outlives_the_engine_timer_and_stops_when_its_window_closes(
    catalog, engines, clock, trigger
):
    """No client activity reaches a scheduled or run-now run: its hold does not age the engine; its window ends it."""
    ts = _server()
    run = await _rail_run(ts, trigger=trigger, ttl=4 * CONST_ENGINE_IDLE_TTL)
    engine = run.task
    assert not run.ages_engine and not engine.ages

    # Three and a half engine timers with nothing from any client: still running, still held
    for _ in range(35):
        clock.advance(CONST_ENGINE_IDLE_TTL / 10)
        await ts._ttl_cycle()
    assert engines == [] and engine.is_live and ts._task_control[run.key] is run

    # The window closes: its hold was the last, so the engine stops with it
    # (a deployment run's control stays for its terminal events, then the
    # cleanup pass removes it)
    clock.advance(CONST_ENGINE_IDLE_TTL / 2)
    await ts._ttl_cycle()
    assert engines == [(engine, 'ttl')] and not engine.is_live


@pytest.mark.asyncio
async def test_a_name_call_control_still_ages_its_engine(catalog, engines, clock):
    """A ``submit`` control is request-driven: with no request for one timer its engine stops, the control stays."""
    ts = _server()
    call = await _rail_run(ts, trigger='submit', ttl=4 * CONST_ENGINE_IDLE_TTL, source='webhook_1')
    engine = call.task
    assert call.ages_engine and engine.ages

    clock.advance(CONST_ENGINE_IDLE_TTL)
    await ts._ttl_cycle()
    assert engines == [(engine, 'ttl')] and call.dormant and ts._task_control[call.key] is call


@pytest.mark.asyncio
async def test_a_crash_inside_a_window_restarts_and_a_restart_pending_when_it_closes_does_nothing(
    catalog, engines, clock, restarts, monkeypatch
):
    """Inside its window a scheduled run's engine is a listener's: a crash restarts it; once the window closed, nothing does."""
    ts = _server()
    run = await _rail_run(ts, trigger='schedule', ttl=4 * CONST_ENGINE_IDLE_TTL)

    # A crash inside the window: started again after its backoff, though no request reaches it
    crashed = run.task
    await _crash(crashed)
    await _settle(ts)
    assert run.task is not crashed and run.engine_state == 'running' and restarts.slept == [5.0]
    assert not run.task.ages

    # Another crash, its restart still waiting out the backoff when the window closes
    gate = asyncio.Event()

    async def held(seconds):
        """The backoff, held open until the test lets it pass."""
        # Recorded like the fixture's, then waiting for the gate
        restarts.slept.append(seconds)
        await gate.wait()

    # On task_server alone. Held open on asyncio itself, this waits for the gate on behalf of
    # every coroutine that sleeps while the gate is shut -- including pytest's own -- so the test
    # would be holding far more than the backoff it means to hold.
    patch_module_sleep(monkeypatch, task_server, held)
    second = run.task
    await _crash(second)
    clock.advance(4 * CONST_ENGINE_IDLE_TTL)
    await ts._ttl_cycle()
    assert run.key not in ts._task_control and second.holds == frozenset()

    # The pending restart finds no holder and starts nothing
    gate.set()
    await _settle(ts)
    assert restarts.slept == [5.0, 10.0] and dict(ts._engines) == {} and engines == []


@pytest.mark.asyncio
async def test_a_pass_pops_only_the_due_controls(catalog, engines, clock):
    """The pass touches the heap's due head only, never the whole registry."""
    ts = _server()
    for n in range(50):
        await _start(ts, _pipeline(), user=f'user-{n}', ttl=600)
    due = await _start(ts, _pipeline(), user='user-due', ttl=60)

    clock.advance(60)
    popped = await ts._ttl_cycle()

    assert popped == 1
    assert due.key not in ts._task_control
    assert len(ts._task_control) == 50
    assert len(ts._control_expiry) == 50

    # Nothing else is due: the next pass pops nothing
    clock.advance(60)
    assert await ts._ttl_cycle() == 0


@pytest.mark.asyncio
async def test_activity_after_scheduling_reschedules_the_control(catalog, engines, clock):
    """A control active since it was scheduled is re-pushed, not released at its stale deadline."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=60)

    clock.advance(50)
    control.touch()

    # The stale deadline comes up: popped, re-pushed at last activity + ttl
    clock.advance(10)
    assert await ts._ttl_cycle() == 1
    assert ts._task_control[control.key] is control
    ((deadline, _, _),) = ts._control_expiry
    assert deadline == clock.now + 50

    # Not yet due one second short of it; released at it
    clock.advance(49)
    assert await ts._ttl_cycle() == 0
    assert control.live
    clock.advance(1)
    await ts._ttl_cycle()
    assert not control.live


@pytest.mark.asyncio
async def test_a_data_request_is_activity_of_its_own_control_only(catalog, engines, clock):
    """A pipe request through one control restarts that control's clock and no other."""
    ts = _server()
    caller = await _start(ts, _pipeline(), user='user-a', ttl=60)
    other = await _start(ts, _copy(), user='user-a', ttl=60)
    engine = caller.task
    engine.wait_for_running = AsyncMock()
    engine._send_data = AsyncMock(return_value={'body': {'ok': True}})
    conn = _data_conn(ts, caller)

    clock.advance(45)
    await DataCommands.on_rrext_process(conn, {'arguments': {'token': caller.address, 'subcommand': 'open'}})

    assert caller.idle_seconds() == 0.0
    assert other.idle_seconds() == 45.0

    # The other holder lapses at its own 60s; the caller does not
    clock.advance(15)
    await ts._ttl_cycle()
    assert other.key not in ts._task_control
    assert ts._task_control[caller.key] is caller


@pytest.mark.asyncio
async def test_pipeline_events_are_activity_of_the_run_whose_request_made_them_only(catalog, engines, clock):
    """A sent run's events restart its own idle clock: a busy neighbour on the engine keeps no idle run alive."""
    ts = _server()
    busy = await _start(ts, _pipeline(), user='user-a', ttl=60)
    idle = await _start(ts, _copy(), user='user-a', ttl=60)
    engine = busy.task
    assert engine is idle.task and not engine.self_driven
    engine._forward_task_event = AsyncMock()
    # The busy run's request tree, claimed for it as its open claims it
    ts.trace_owners.claim(engine.trace_ref(7), busy.key, 1)

    # The busy run's request works on: its tree's events, and the engine's untagged status, every 30s
    for _ in range(2):
        clock.advance(30)
        await engine.on_event({'event': 'apaevt_sse', 'body': {'traceId': 7, 'type': 'progress'}})
        await engine.on_event({'event': 'apaevt_status_message', 'body': {'message': 'working'}})
        await ts._ttl_cycle()

    # The idle run lapsed at its own 60s; the busy one and the engine stay
    assert busy.idle_seconds() == 0.0
    assert idle.key not in ts._task_control
    assert ts._task_control[busy.key] is busy
    assert engines == []


@pytest.mark.asyncio
async def test_a_self_driven_runs_engine_events_are_its_activity(catalog, engines, clock):
    """A scan's work reaches its run by no request: every event its engine sends restarts the run's idle clock."""
    ts = _server()
    scan = await _start(ts, _pipeline(), user='user-a', ttl=60, source='prompt_1')
    engine = scan.task
    assert engine.self_driven
    engine._forward_task_event = AsyncMock()

    clock.advance(45)
    await engine.on_event({'event': 'apaevt_status_message', 'body': {'message': 'scanning'}})

    assert scan.idle_seconds() == 0.0


# =============================================================================
# RESTART ON REQUEST
# =============================================================================


async def _idle_out(ts, clock) -> None:
    """Let every engine reach its inactivity timer and run the pass."""
    clock.advance(CONST_ENGINE_IDLE_TTL)
    await ts._ttl_cycle()


async def _attach(ts, target, account, require=None):
    """The control ``resolve_target`` attaches to for ``target``: registered controls only, nothing starts."""
    return (await ts.resolve_target(account, target, require, mode=RESOLVE_ATTACH)).control


async def _resolve(ts, target, account, require=None):
    """The control ``resolve_target`` answers ``target`` with, a publication started when needed."""
    return (await ts.resolve_target(account, target, require)).control


def _data_conn(ts, control):
    """A DataCommands whose resolution always lands on ``control`` (no transport, no auth).

    The test's own server answers every address with ``control``:
    ``ts.resolve_target`` is replaced for the test (each test builds its own
    server), so a frame by address is counted on it.
    """
    conn = DataCommands.__new__(DataCommands)
    conn._server = ts
    conn._connection_id = 1
    conn._account_info = _caller()
    conn.get_control = MagicMock(return_value=control)
    ts.resolve_target = AsyncMock(return_value=Resolution(None, control, None, False))
    conn.build_response = lambda request, body: {'body': body}
    conn.debug_message = MagicMock()
    conn.verify_team_permission = lambda team_id, perm: None
    return conn


@pytest.fixture
def serving(monkeypatch):
    """Engines that answer data requests at once, each frame written as the real data path writes it."""

    async def answered(
        request: Dict[str, Any], *, stream: bool = False, on_send: Optional[Callable[[], None]] = None
    ) -> Dict[str, Any]:
        frame_written(on_send)
        return {'body': {'ok': True}}

    monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())
    monkeypatch.setattr(TaskEngine, '_send_data', AsyncMock(side_effect=answered))


@pytest.mark.asyncio
async def test_a_request_on_a_dormant_control_restarts_the_engine_under_the_same_key(catalog, engines, clock, serving):
    """No error, no re-resolve: the request starts a new engine of the same key and the control follows it."""
    ts = _server()
    deployment = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='docBrain')
    control = await _start(
        ts, _pipeline(), user='', run_kind='deploy', owner_kind='team', deployment=deployment, ttl=3600
    )
    key_before, stopped = control.key, control.task
    await _idle_out(ts, clock)
    assert control.dormant

    response = await DataCommands.on_rrext_process(
        _data_conn(ts, control), {'arguments': {'token': control.address, 'subcommand': 'open'}}
    )

    assert response == {'body': {'ok': True}}
    engine = control.task
    assert engine is not stopped
    assert engine.engine_key == stopped.engine_key
    assert ts._engines == {engine.engine_key: engine}
    assert engine.holds == {control.key} and stopped.holds == frozenset()
    assert (control.key, control.deployment, control.ttl) == (key_before, deployment, 3600)
    assert ts._task_control[control.key] is control
    assert not control.dormant and control.engine_state == 'running'
    assert any(entry[2]() is engine for entry in ts._engine_expiry)


@pytest.mark.asyncio
async def test_a_restart_carries_the_stopped_engines_shape(catalog, engines, clock):
    """An isolated engine with a custom thread count restarts with the same key, threads and arguments."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', threads=4, args=['--isolated'], ttl=3600)
    stopped = control.task
    await _idle_out(ts, clock)

    engine = await ts.ensure_engine(control)

    assert engine.engine_key == stopped.engine_key and not engine.shared
    assert engine._threads == 4 and engine._launch_args['args'] == ['--isolated']
    assert stopped.self_driven is False and engine.self_driven is False


@pytest.mark.asyncio
async def test_a_shared_engine_restarted_by_any_holder_is_still_nobodys(catalog, engines, clock):
    """A dormant holder of a shared engine starts it again under the bare key, with no identity of its own lent."""
    ts = _server()
    a = await _publish(ts, _pipeline(), user='user-a', ttl=3600)
    b = await _publish(ts, _pipeline(), user='user-b', ttl=3600)
    stopped = a.task
    await _idle_out(ts, clock)
    assert a.dormant and b.dormant

    engine = await ts.ensure_engine(b)

    assert engine is not stopped and engine.engine_key == stopped.engine_key and engine.shared
    assert (engine.client_id, engine.org_id, engine.address) == ('', '', '')
    # The other holder attaches to the one new engine on its next request
    assert await ts.ensure_engine(a) is engine and engine.holds == {a.key, b.key}


@pytest.mark.asyncio
async def test_concurrent_requests_after_a_stop_start_one_engine(catalog, engines, clock, monkeypatch):
    """Concurrent restarters, through one control or several, attach to the one new engine."""
    ts = _server()
    a = await _start(ts, _pipeline(), user='user-a', ttl=3600)
    b = await _start(ts, _copy(), user='user-a', ttl=3600)
    stopped = a.task
    await _idle_out(ts, clock)

    created = []

    async def slow_start(self):
        created.append(self)
        await asyncio.sleep(0.01)

    monkeypatch.setattr(TaskEngine, 'start_task', slow_start)
    results = await asyncio.gather(ts.ensure_engine(a), ts.ensure_engine(a), ts.ensure_engine(b))

    assert len(created) == 1
    assert all(engine is created[0] for engine in results)
    assert a.task is b.task is created[0]
    assert created[0].holds == {a.key, b.key}
    assert created[0].engine_key == stopped.engine_key
    assert ts._engines.starting == frozenset()


@pytest.mark.asyncio
async def test_status_shows_stopped_then_running(catalog, engines, clock, serving):
    """Holders see the engine stopped while dormant, and running once a request starts it."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=3600)
    conn = SimpleNamespace(
        _account_info=_account('user-a'),
        get_control=MagicMock(return_value=control),
        verify_permission=lambda perm: None,
        build_response=lambda request, body: {'body': body},
        debug_message=MagicMock(),
        verify_team_permission=lambda team_id, perm: None,
    )

    status = await TaskCommands.on_rrext_get_task_status(conn, {'arguments': {}})
    assert status['body']['engineState'] == 'running'

    await _idle_out(ts, clock)
    status = await TaskCommands.on_rrext_get_task_status(conn, {'arguments': {}})
    assert status['body']['engineState'] == 'stopped'

    await DataCommands.on_rrext_process(_data_conn(ts, control), {'arguments': {'subcommand': 'open'}})
    status = await TaskCommands.on_rrext_get_task_status(conn, {'arguments': {}})
    assert status['body']['engineState'] == 'running'


@pytest.mark.asyncio
async def test_a_dormant_control_still_resolves(catalog, engines, clock):
    """A dormant control answers its address: its next request starts the engine."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=3600)
    await _idle_out(ts, clock)

    assert await _attach(ts, control.address, _account('user-a'), 'task.data') is control


@pytest.mark.asyncio
async def test_a_failed_restart_leaves_the_control_dormant(catalog, engines, clock, monkeypatch):
    """A start that fails puts the control back on its stopped engine; the next request tries again."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=3600)
    stopped = control.task
    await _idle_out(ts, clock)

    async def failing_start(self):
        raise RuntimeError('no ports')

    monkeypatch.setattr(TaskEngine, 'start_task', failing_start)
    with pytest.raises(RuntimeError, match='no ports'):
        await ts.ensure_engine(control)

    assert control.task is stopped and control.dormant
    assert stopped.holds == {control.key}
    assert ts._engines == {} and ts._engines.starting == frozenset()


@pytest.mark.asyncio
async def test_terminate_on_a_dormant_dev_control_means_gone(catalog, engines, clock):
    """Stop means gone: a dormant sent run's control is removed, its stopped engine is not stopped twice."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=3600)
    engine = control.task
    await _idle_out(ts, clock)

    await ts.stop_task(control.key)

    assert ts._task_control == {}
    assert engines == [(engine, 'ttl')]


@pytest.mark.asyncio
async def test_a_spec_call_on_a_dormant_control_reuses_it_and_starts_its_engine(catalog, engines, clock):
    """Play on a dormant control of the same identity answers with that control and starts its engine."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=3600)
    stopped = control.task
    await _idle_out(ts, clock)

    again = await _start(ts, _pipeline(), user='user-a')

    assert again is control
    assert control.task is not stopped and control.engine_state == 'running'


# =============================================================================
# CRASH RESTART
# =============================================================================


async def _crash(engine, exit_code=139) -> None:
    """The subprocess dies on its own: its exit code, then the real teardown."""
    engine._status.exitCode = exit_code
    engine._status.exitMessage = 'Segmentation fault'
    engine._exit_event_seen = True
    await engine._terminated()


def _lister(ts, user):
    """A TaskCommands stand-in listing as ``user``, with the real rule of whose pipeline source it may read."""
    lister = SimpleNamespace(
        _server=ts,
        _account_info=_account(user),
        verify_permission=lambda perm: None,
        build_response=lambda request, body: {'body': body},
        debug_message=MagicMock(),
        verify_team_permission=lambda team_id, perm: None,
    )
    lister._reads_source = MethodType(TaskCommands._reads_source, lister)
    return lister


def _listed(response) -> List[tuple]:
    """The (address, engineState) pairs of an rrext_get_tasks response (the token slot is the control id)."""
    return [(task['address'], task['engineState']) for task in response['body']['tasks']]


@pytest.mark.asyncio
async def test_a_crash_after_running_leaves_the_controls_dormant_and_restarts(catalog, engines, serving):
    """A crash after the running confirmation is a timer stop: holders stay, the next request restarts the key."""
    ts = _server()
    a = await _start(ts, _pipeline(), user='user-a', ttl=3600)
    b = await _start(ts, _copy(), user='user-a', ttl=3600)
    crashed = a.task
    assert crashed.state is EngineState.RUNNING

    await _crash(crashed)

    # Both holders stay, dormant; the crashed engine left the pool
    assert crashed.dormant_reason == 'crash'
    assert a.dormant and b.dormant
    assert a.engine_state == 'stopped' and b.engine_state == 'stopped'
    assert ts._task_control[a.key] is a and ts._task_control[b.key] is b
    assert ts._engines == {}
    assert await _attach(ts, a.address, _account('user-a'), 'task.data') is a

    # The next request starts the same key again, with no error
    response = await DataCommands.on_rrext_process(_data_conn(ts, a), {'arguments': {'subcommand': 'open'}})
    assert response == {'body': {'ok': True}}
    assert a.task is not crashed and a.task.engine_key == crashed.engine_key
    assert ts._engines == {crashed.engine_key: a.task}
    assert not a.dormant and a.engine_state == 'running'

    # The other holder attaches to the new engine on its own next request
    assert await ts.ensure_engine(b) is a.task


@pytest.mark.asyncio
async def test_a_crash_before_running_is_not_retried(catalog, engines, monkeypatch):
    """An engine that never confirmed running is not restarted: the control sees the failure, as before."""
    ts = _server()

    async def start_without_running(self):
        return None

    monkeypatch.setattr(TaskEngine, 'start_task', start_without_running)
    control = await _start(ts, _pipeline(), user='user-a', ttl=3600)
    failed = control.task
    assert control.engine_state == 'starting'

    await _crash(failed, exit_code=1)

    # Not dormant, not live: a finished run, removed by the cleanup pass
    assert failed.dormant_reason is None and failed.state is EngineState.FAILED
    assert not control.dormant and not control.live
    assert control.engine_state == 'stopped'
    assert await ts.ensure_engine(control) is failed
    assert _listed(await TaskCommands.on_rrext_get_tasks(_lister(ts, 'user-a'), {})) == []


@pytest.mark.asyncio
async def test_a_failed_restart_of_a_dormant_control_rolls_back_to_dormant(catalog, engines, monkeypatch):
    """A dormant control whose restarted engine dies before confirming running stays dormant so the next request retries."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=3600)
    crashed = control.task
    await _crash(crashed)
    assert control.dormant and control.task is crashed

    # The restarted engine enters STARTING and then crashes before confirming running
    normal_start = TaskEngine.start_task

    async def start_without_running(self):
        self.state = EngineState.STARTING

    monkeypatch.setattr(TaskEngine, 'start_task', start_without_running)
    restarted = await ts.ensure_engine(control)
    assert restarted is not crashed and control.task is restarted and restarted.state is EngineState.STARTING

    await _crash(restarted, exit_code=1)

    # Rolled back to the dormant engine, out of the pool, and ready for the next request
    assert restarted.state is EngineState.FAILED and restarted.engine_key not in ts._engines
    assert control.task is crashed and control.dormant and control.live
    assert control.key in crashed.holds and control.key not in restarted.holds

    monkeypatch.setattr(TaskEngine, 'start_task', normal_start)
    recovered = await ts.ensure_engine(control)
    assert recovered is not crashed and recovered is not restarted
    assert recovered.state is EngineState.RUNNING and control.task is recovered and not control.dormant


@pytest.mark.asyncio
async def test_failed_restart_teardown_does_not_send_final_summary_to_rolled_back_control(
    catalog, engines, monkeypatch
):
    """A failed engine's teardown sends no final summary to a control already rolled back to its previous engine."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=3600)
    crashed = control.task
    await _crash(crashed)
    assert control.dormant and control.task is crashed

    async def start_without_running(self):
        self.state = EngineState.STARTING

    monkeypatch.setattr(TaskEngine, 'start_task', start_without_running)
    restarted = await ts.ensure_engine(control)
    assert control.task is restarted

    broadcasts: List[Any] = []
    real_broadcast = ts.broadcast_task_event

    async def capture_broadcast(*, event_type, key, event, **kwargs):
        broadcasts.append((key, event))
        return await real_broadcast(event_type=event_type, key=key, event=event, **kwargs)

    monkeypatch.setattr(ts, 'broadcast_task_event', capture_broadcast)
    await _crash(restarted, exit_code=1)

    assert control.task is crashed and control.key not in restarted.holds
    failed_summaries = [
        ev
        for key, ev in broadcasts
        if key == control.key
        and ev.get('event') == 'apaevt_status_update'
        and ev.get('body', {}).get('engineKey') == restarted.engine_key
        and (ev.get('body', {}).get('final') or ev.get('body', {}).get('completed'))
    ]
    assert failed_summaries == []


@pytest.mark.asyncio
async def test_failed_restart_rollback_emits_lifecycle_end_when_begin_was_announced(catalog, engines, monkeypatch):
    """A rolled-back failed start suppresses final summaries but sends a scoped lifecycle end for its announced begin."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=3600)
    crashed = control.task
    await _crash(crashed)
    assert control.dormant and control.task is crashed

    async def start_without_running(self):
        self.state = EngineState.STARTING

    monkeypatch.setattr(TaskEngine, 'start_task', start_without_running)
    restarted = await ts.ensure_engine(control)
    assert control.task is restarted

    await ts.broadcast_task_event(
        event_type=EVENT_TYPE.TASK,
        key=control.key,
        event={'event': 'apaevt_task', 'body': {'action': 'begin'}},
        engine=restarted,
    )
    assert control.run_engine is restarted and control.run_ended is False

    fanned: List[Any] = []
    real_fan_out = ts._fan_out_task_event

    async def capture_fan_out(event_type, key, event, opener):
        fanned.append((key, event))
        return await real_fan_out(event_type, key, event, opener)

    monkeypatch.setattr(ts, '_fan_out_task_event', capture_fan_out)
    await _crash(restarted, exit_code=1)

    assert control.task is crashed and control.key not in restarted.holds
    assert control.run_ended is True
    failed_summaries = [
        ev
        for key, ev in fanned
        if key == control.key
        and ev.get('event') == 'apaevt_status_update'
        and ev.get('body', {}).get('engineKey') == restarted.engine_key
        and (ev.get('body', {}).get('final') or ev.get('body', {}).get('completed'))
    ]
    assert failed_summaries == []
    ends = [
        ev
        for key, ev in fanned
        if key == control.key and ev.get('event') == 'apaevt_task' and ev.get('body', {}).get('action') == 'end'
    ]
    assert len(ends) == 1


@pytest.mark.asyncio
async def test_failed_restart_rollback_lifecycle_end_cannot_end_newer_engine(catalog, engines, monkeypatch):
    """A late rollback end scoped to the failed engine is dropped if a newer engine already began."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=3600)
    failed = control.task
    newer = MagicMock()

    await ts.broadcast_task_event(
        event_type=EVENT_TYPE.TASK,
        key=control.key,
        event={'event': 'apaevt_task', 'body': {'action': 'begin'}},
        engine=newer,
    )
    assert control.run_engine is newer and control.run_ended is False

    fanned: List[Any] = []
    real_fan_out = ts._fan_out_task_event

    async def capture_fan_out(event_type, key, event, opener):
        fanned.append((key, event))
        return await real_fan_out(event_type, key, event, opener)

    monkeypatch.setattr(ts, '_fan_out_task_event', capture_fan_out)
    await ts.announce_failed_start_ended(control.key, failed)

    assert fanned == []
    assert control.run_ended is False and control.run_engine is newer


@pytest.mark.asyncio
async def test_a_failed_listener_restart_reschedules_backoff_once(catalog, engines, monkeypatch):
    """A crashed listener whose restart fails (async STARTING death or sync start_task) schedules one retry, not two."""
    real_sleep = asyncio.sleep
    waiters: List[asyncio.Event] = []
    slept: List[float] = []

    async def gated_sleep(seconds):
        slept.append(seconds)
        e = asyncio.Event()
        waiters.append(e)
        await e.wait()

    monkeypatch.setattr(asyncio, 'sleep', gated_sleep)
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=0)
    crashed = control.task
    await _crash(crashed)
    await real_sleep(0)
    assert len(ts._engine_restarts[control.key]) == 1 and len(ts._restart_tasks) == 1

    # 1. Async death in STARTING after start_task() returns
    async def start_without_running(self):
        self.state = EngineState.STARTING

    monkeypatch.setattr(TaskEngine, 'start_task', start_without_running)
    first_tasks = list(ts._restart_tasks)
    waiters.pop(0).set()
    await asyncio.gather(*first_tasks)
    restarted = control.task
    assert restarted is not crashed and restarted.state is EngineState.STARTING and not ts._restart_tasks

    await _crash(restarted, exit_code=1)
    await real_sleep(0)
    assert control.task is crashed and control.dormant
    assert len(ts._engine_restarts[control.key]) == 2 and len(ts._restart_tasks) == 1

    # 2. Synchronous start_task() failure that invokes _terminated() before re-raising
    async def sync_fail_after_terminated(self):
        self.state = EngineState.STARTING
        self._start_failed = True
        await _crash(self, exit_code=1)
        raise RuntimeError('start failed')

    monkeypatch.setattr(TaskEngine, 'start_task', sync_fail_after_terminated)
    second_tasks = list(ts._restart_tasks)
    waiters.pop(0).set()
    await asyncio.gather(*second_tasks)
    await real_sleep(0)
    assert control.task is crashed and control.dormant
    assert len(ts._engine_restarts[control.key]) == 3 and len(ts._restart_tasks) == 1
    assert slept == [5, 10, 20]
    for t in list(ts._restart_tasks):
        t.cancel()
    await asyncio.gather(*list(ts._restart_tasks), return_exceptions=True)


@pytest.mark.asyncio
async def test_a_natural_completion_is_not_a_crash(catalog, engines):
    """An engine that exits with code 0 after running completed: no restart."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=3600)

    await _crash(control.task, exit_code=0)

    assert control.task.dormant_reason is None
    assert not control.dormant and not control.live


@pytest.mark.asyncio
async def test_an_operator_stop_never_restarts(catalog, engines):
    """rrext_engine_stop is not a crash: holders are told engine_unavailable and nothing restarts."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=3600)
    engine = control.task

    await ts.stop_engine(engine.engine_key, 'maintenance')
    await engine._terminated()

    assert engine.dormant_reason is None and not control.dormant
    assert await ts.ensure_engine(control) is engine
    assert len(engines) == 1
    with pytest.raises(TaskError) as told:
        await _attach(ts, control.address, _account('user-a'), 'task.data')
    assert told.value.code == TaskError.ENGINE_UNAVAILABLE


@pytest.mark.asyncio
async def test_terminate_after_a_crash_still_means_gone(catalog, engines):
    """Stop means gone: terminate on a crash-dormant sent run's control removes it without a second stop."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=3600)
    await _crash(control.task)

    await ts.stop_task(control.key)

    assert ts._task_control == {}
    assert engines == []


@pytest.mark.asyncio
async def test_task_lists_show_dormant_and_starting_controls(catalog, engines, clock, monkeypatch):
    """rrext_get_tasks lists a dormant control as 'stopped' and a restarting one as 'starting'."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=3600)
    lister = _lister(ts, 'user-a')
    assert _listed(await TaskCommands.on_rrext_get_tasks(lister, {})) == [(control.address, 'running')]

    # Dormant: listed, stopped
    await _idle_out(ts, clock)
    assert _listed(await TaskCommands.on_rrext_get_tasks(lister, {})) == [(control.address, 'stopped')]

    # Restarting: listed, starting, while the start runs and until the
    # engine confirms running
    release = asyncio.Event()

    async def slow_start(self):
        await release.wait()

    monkeypatch.setattr(TaskEngine, 'start_task', slow_start)
    restart = asyncio.ensure_future(ts.ensure_engine(control))
    await asyncio.sleep(0)
    assert _listed(await TaskCommands.on_rrext_get_tasks(lister, {})) == [(control.address, 'starting')]

    release.set()
    engine = await restart
    assert _listed(await TaskCommands.on_rrext_get_tasks(lister, {})) == [(control.address, 'starting')]
    engine._confirm_running()
    assert _listed(await TaskCommands.on_rrext_get_tasks(lister, {})) == [(control.address, 'running')]


@pytest.mark.asyncio
async def test_status_shows_starting_while_in_the_start_gate(catalog, engines, clock, monkeypatch):
    """The status body reads 'starting' while a request waits in the gate for its stopped engine."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=3600)
    other = await _start(ts, _copy(), user='user-a', ttl=3600)
    conn = SimpleNamespace(
        _account_info=_account('user-a'),
        get_control=MagicMock(return_value=control),
        verify_permission=lambda perm: None,
        build_response=lambda request, body: {'body': body},
        debug_message=MagicMock(),
        verify_team_permission=lambda team_id, perm: None,
    )
    await _idle_out(ts, clock)

    # Another holder's restart holds the gate; this control waits behind it
    release = asyncio.Event()

    async def slow_start(self):
        await release.wait()
        self._confirm_running()

    monkeypatch.setattr(TaskEngine, 'start_task', slow_start)
    first = asyncio.ensure_future(ts.ensure_engine(other))
    await asyncio.sleep(0)
    waiting = asyncio.ensure_future(ts.ensure_engine(control))
    await asyncio.sleep(0)
    assert control.task.dormant_reason == 'ttl'

    status = await TaskCommands.on_rrext_get_task_status(conn, {'arguments': {}})
    assert status['body']['engineState'] == 'starting'

    release.set()
    await asyncio.gather(first, waiting)
    status = await TaskCommands.on_rrext_get_task_status(conn, {'arguments': {}})
    assert status['body']['engineState'] == 'running'
    assert not control.engine_starting


@pytest.mark.asyncio
async def test_publisher_disable_releases_the_deployment_holds(catalog, engines):
    """Disable releases every hold that resolved through the deployment; others keep the engine."""
    ts = _server()
    deployed = await _publish(ts, _pipeline(), user='user-a', rung='me')
    other = await _publish(ts, _pipeline(), user='user-b', rung='me')
    assert other.task is deployed.task and deployed.rung == 'me'

    # Enabling releases nothing
    await deploy_events.release_deployment_holds(ts, 'org-1', '=user/user-a', 'docBrain', 'enabled')
    assert deployed.key in ts._task_control

    await deploy_events.release_deployment_holds(ts, 'org-1', '=user/user-a', 'docBrain', 'disabled')
    assert deployed.key not in ts._task_control
    assert ts._task_control[other.key] is other
    assert other.task.holds == {other.key}
    assert engines == []


@pytest.mark.asyncio
async def test_publisher_remove_stops_an_engine_only_the_deployment_held(catalog, engines):
    """With no other holder the kill switch stops the engine: no back door."""
    ts = _server()
    deployment = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='docBrain')
    run = await _start(ts, _pipeline(), user='', run_kind='deploy', owner_kind='team', deployment=deployment)
    engine = run.task

    await deploy_events.release_deployment_holds(ts, 'org-1', '=team/team-1', 'docBrain', 'removed')

    assert ts._task_control == {}
    assert engines == [(engine, 'unpublished')]
    assert ts._engines == {}


@pytest.mark.asyncio
async def test_a_deployment_revoked_while_its_run_started_is_never_registered(catalog, engines):
    """The dispatch read the deployment enabled, then it was disabled while the artifact loaded: refused."""
    ts = _server()
    deployment = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='docBrain')
    state_epoch = time.monotonic()
    await asyncio.sleep(0.05)  # the artifact loads (a monotonic tick is 15 ms on Windows)
    await ts.release_deployment_holds(deployment)  # the disable lands after the state read

    with pytest.raises(TaskError) as err:
        await ts.start_task(
            {'command': 'execute', 'arguments': {'pipeline': _pipeline()}},
            MagicMock(),
            client_id='',
            user_id='',
            team_id='team-1',
            org_id='org-1',
            owner_kind='team',
            rung='team',
            developer_id='acme',
            deployment=deployment,
            deployment_epoch=state_epoch,
        )
    assert (err.value.code, err.value.reason) == (TaskError.ENGINE_UNAVAILABLE, 'unpublished')
    assert ts._task_control == {}
    assert ts._engines == {}

    # A state read AFTER the revocation (a re-enable, a later fire) registers as before
    await asyncio.sleep(0.05)
    run = await _start(ts, _pipeline(), user='', run_kind='deploy', owner_kind='team', deployment=deployment)
    assert run.key in ts._task_control


@pytest.mark.asyncio
async def test_a_hold_the_release_pass_could_not_drop_is_refused_on_its_next_request(
    catalog, engines, members, monkeypatch
):
    """One failed remove never leaves a disabled deployment serving: the pass goes on, reports, and the resolver refuses."""
    ts = _server()
    deployment = DeploymentRef(org_id='org-1', team_id='=user/user-a', project_id='docBrain')
    first = await _start(ts, _pipeline(), run_kind='deploy', owner_kind='user', deployment=deployment)
    second = await _start(
        ts, _pipeline(), run_kind='deploy', owner_kind='user', deployment=deployment, token='docBrain2'
    )
    assert await _attach(ts, first.address, _account('user-a'), 'task.data') is first
    await asyncio.sleep(0.05)  # the disable comes later than the registrations

    real_remove = ts.remove_task

    async def flaky_remove(key, **kwargs):
        if key == first.key:
            raise RuntimeError('store hiccup')
        await real_remove(key, **kwargs)

    monkeypatch.setattr(ts, 'remove_task', flaky_remove)
    with pytest.raises(RuntimeError, match='1 hold'):
        await ts.release_deployment_holds(deployment)

    # The second hold went; the first is still registered but refused, and dropped, on its next request
    assert second.key not in ts._task_control
    assert first.key in ts._task_control
    with pytest.raises(TaskError) as err:
        await _attach(ts, first.address, _account('user-a'), 'task.data')
    assert (err.value.code, err.value.reason) == (TaskError.ENGINE_UNAVAILABLE, 'unpublished')
    assert first.key not in ts._task_control


@pytest.mark.asyncio
async def test_a_spec_that_cannot_be_keyed_is_refused_at_start(catalog, engines):
    """An unknown node is engine_start_failed, never a private key over the raw config."""
    ts = _server()
    unknown = {'id': 'x_1', 'provider': 'rocketride.no_such_node', 'config': {}}

    with pytest.raises(TaskError) as err:
        await _start(ts, _pipeline(extra=unknown))
    assert err.value.code == TaskError.ENGINE_START_FAILED
    assert ts._task_control == {} and ts._engines == {}


@pytest.mark.asyncio
async def test_a_refusal_before_a_shared_engine_starts_names_its_own_reason(catalog, engines):
    """A shared engine's holders read a fixed end, but a start refused before any engine names what refused it."""
    ts = _server()
    unknown = {'id': 'x_1', 'provider': 'rocketride.no_such_node', 'config': {}}
    deployment = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='docBrain')

    # A team's publication, on its team's rung: the rung whose engines are shared
    with pytest.raises(TaskError) as err:
        await _start(ts, _pipeline(extra=unknown), user='', run_kind='deploy', owner_kind='team', deployment=deployment)

    assert err.value.code == TaskError.ENGINE_START_FAILED
    assert str(err.value).startswith('The pipeline cannot start: ') and 'no_such_node' in str(err.value)
    assert ts._task_control == {} and ts._engines == {}
    # The same publication without the unknown node runs on a shared engine
    control = await _start(ts, _pipeline(), user='', run_kind='deploy', owner_kind='team', deployment=deployment)
    assert control.task.shared


@pytest.mark.asyncio
async def test_a_restart_keeps_the_id_and_the_engine_when_the_shape_holds(catalog, engines):
    """A restart puts the new spec on the same control: its id, its engine and both holds stay."""
    ts = _server()
    dev = await _start(ts, _pipeline(), user='user-a')
    deployed = await _start(ts, _copy(), user='user-a')
    assert dev.task is deployed.task
    engine, old_hash = dev.task, dev.config_hash

    conn = MagicMock()
    conn._account_info = _account('user-a')
    result = await ts.restart_task(
        {'arguments': {'token': dev.control_id, 'pipeline': _pipeline(instructions='second draft')}}, conn=conn
    )

    assert result['token'] == dev.control_id and ts._task_control[dev.key] is dev
    assert result['converged'] == 'none' and result['address'] == dev.address
    assert dev.task is engine and deployed.task is engine
    assert engine.holds == {dev.key, deployed.key}
    assert engines == [], 'the engine both controls hold was never stopped'
    assert dev.pipeline['components'][1]['config']['instructions'] == 'second draft'
    assert dev.config_hash != old_hash


@pytest.mark.asyncio
async def test_a_restart_onto_another_shape_keeps_the_other_holder_and_the_subscriptions(catalog, engines, monkeypatch):
    """The other holder keeps its engine unchanged; the monitors keyed by the project stay with the same control."""
    ts = _server()
    dev = await _start(ts, _pipeline(), user='user-a')
    deployed = await _start(ts, _copy(), user='user-a')
    old_engine = dev.task

    # Every engine start from here on is recorded: the restart must make none
    starts = []
    start = TaskEngine.start_task

    async def recorded_start(self):
        """The fixture's start, recorded."""
        starts.append(self)
        await start(self)

    monkeypatch.setattr(TaskEngine, 'start_task', recorded_start)
    rewired = _pipeline()
    rewired['components'][1]['input'] = [{'lane': 'text', 'from': 'webhook_1'}]
    watcher = MagicMock()
    watcher._monitors = {'p.dev.user-a.docBrain.webhook_1': 4}
    watcher.send_task_event = AsyncMock()
    ts._connections = {1: watcher}

    conn = MagicMock()
    conn._account_info = _account('user-a')
    result = await ts.restart_task({'arguments': {'token': dev.control_id, 'pipeline': rewired}}, conn=conn)

    assert result['token'] == dev.control_id and dev.moved and deployed.task is old_engine
    assert old_engine.holds == {deployed.key}
    assert engines == [], 'nothing was stopped for the other holder'
    assert starts == [], 'the restart started no engine'
    assert watcher._monitors == {'p.dev.user-a.docBrain.webhook_1': 4}


@pytest.mark.asyncio
async def test_a_restart_refuses_a_foreign_control_id(catalog, engines):
    """Every verb that names a control id re-checks the caller (plan section 1)."""
    ts = _server()
    dev = await _start(ts, _pipeline(), user='user-a')
    conn = MagicMock()
    conn._account_info = _account('user-b')

    with pytest.raises(PermissionError):
        await ts.restart_task({'arguments': {'token': dev.control_id, 'pipeline': _pipeline()}}, conn=conn)
    assert ts._task_control[dev.key] is dev and engines == []


@pytest.mark.asyncio
async def test_a_deployment_revoked_while_a_restart_is_checked_releases_the_control(
    catalog, engines, members, monkeypatch
):
    """A kill switch that lands during the restart's checks takes the control the way it takes every hold."""
    ts = _server()
    deployment = DeploymentRef(org_id='org-1', team_id='=user/user-a', project_id='docBrain')
    run = await _start(ts, _pipeline(), user='user-a', run_kind='deploy', owner_kind='user', deployment=deployment)
    old_engine = run.task
    resolve = task_server.resolve_credentials

    async def revoked_during_setup(control, told=None):
        """Resolve the credentials, the kill switch landing first."""
        # The kill switch lands while the new spec is checked
        await asyncio.sleep(0.05)  # a monotonic tick is 15 ms on Windows
        ts._deployment_revoked[deployment] = time.monotonic()
        return await resolve(control, told)

    monkeypatch.setattr(task_server, 'resolve_credentials', revoked_during_setup)

    conn = MagicMock()
    conn._account_info = _account('user-a')
    with pytest.raises(TaskError) as err:
        await ts.restart_task(
            {'arguments': {'token': run.control_id, 'pipeline': _pipeline(instructions='second draft')}}, conn=conn
        )

    assert (err.value.code, err.value.reason) == (TaskError.ENGINE_UNAVAILABLE, 'unpublished')
    assert ts._task_control == {}, 'the revoked control is not kept'
    assert engines == [(old_engine, 'unpublished')], 'it was the last hold'


@pytest.mark.asyncio
async def test_a_restart_keeps_the_controls_request_trees(catalog, engines):
    """The control's open pipes keep their trace routing through a refused restart and a successful one."""
    ts = _server()
    dev = await _start(ts, _pipeline(), user='user-a')
    ts.trace_owners.claim('trace-1', dev.key, 7)
    rewired = _pipeline()
    rewired['components'][1]['input'] = [{'lane': 'text', 'from': 'webhook_1'}]
    unknown = _pipeline(extra={'id': 'x_1', 'provider': 'rocketride.no_such_node', 'config': {}})
    conn = MagicMock()
    conn._account_info = _account('user-a')

    with pytest.raises(TaskError):
        await ts.restart_task({'arguments': {'token': dev.control_id, 'pipeline': unknown}}, conn=conn)
    assert ts._task_control[dev.key] is dev
    assert ts.trace_owners.owner('trace-1').control_key == dev.key

    await ts.restart_task({'arguments': {'token': dev.control_id, 'pipeline': rewired}}, conn=conn)
    assert ts._task_control[dev.key] is dev
    assert ts.trace_owners.owner('trace-1').control_key == dev.key


@pytest.mark.asyncio
async def test_a_control_whose_engine_is_stopping_is_passed_over_not_reused(catalog, engines):
    """An engine in teardown takes no new hold: a matching spec call creates the replacement on a new engine."""
    ts = _server()
    a = await _start(ts, _pipeline(instructions=['Be brief.']), user='user-a')
    stopping = a.task
    stopping.state = EngineState.STOPPING

    again = await _start(ts, _pipeline(instructions=['Be brief.']), user='user-a')

    assert again is not a and again.task is not stopping
    # The stopping control stays registered: its terminal events are delivered
    # through it, and the stop that began the teardown removes it afterwards
    assert set(ts._task_control) == {a.key, again.key} and stopping.holds == {a.key}
    assert again.task.is_live and again.task.holds == {again.key}


@pytest.mark.asyncio
async def test_a_control_stays_registered_and_reachable_while_its_restart_is_checked(catalog, engines, monkeypatch):
    """An event in flight and a request naming its id both still find the control during the checks."""
    ts = _server()
    dev = await _start(ts, _pipeline(), user='user-a')
    seen = {}
    resolve = task_server.resolve_credentials

    async def during_setup(control, told=None):
        """Resolve the credentials, noting what the registry holds meanwhile."""
        # The new spec is being checked on a copy: the control itself is the
        # registered one of its id, untouched
        seen['registered'] = ts._task_control.get(dev.key) is dev
        seen['checked_on_a_copy'] = control is not dev
        return await resolve(control, told)

    monkeypatch.setattr(task_server, 'resolve_credentials', during_setup)
    conn = MagicMock()
    conn._account_info = _account('user-a')
    result = await ts.restart_task({'arguments': {'token': dev.control_id, 'pipeline': _pipeline()}}, conn=conn)

    assert seen == {'registered': True, 'checked_on_a_copy': True}
    # The same pipeline restarted is the same control, nothing restarted
    assert list(ts._task_control) == [dev.key] and result['token'] == dev.control_id
    assert result['converged'] == 'none' and engines == []


@pytest.mark.asyncio
async def test_the_same_configuration_rewired_moves_the_control_to_another_engine(catalog, engines):
    """Reuse means the same configuration ON THE ENGINE OF THIS SHAPE: a wiring change moves the control in place.

    The start then brings the engine of the new shape up: the control holds it when the start answers.
    """
    ts = _server()
    a = await _start(ts, _pipeline(instructions=['Be brief.']), user='user-a')
    old, old_key, config = a.task, a.spec_engine_key, a.config_hash
    rewired = _pipeline(instructions=['Be brief.'])
    rewired['components'][1]['input'] = [{'lane': 'text', 'from': 'webhook_1'}]

    b = await _start(ts, rewired, user='user-a')

    assert b is a and a.config_hash == config and not a.moved and a.spec_engine_key != old_key
    assert a.task is not old and a.task.engine_key == a.spec_engine_key and a.key in a.task.holds
    assert len(ts._task_control) == 1
    # useExisting stays the explicit path onto the running spec, whatever it runs
    request = {'command': 'execute', 'arguments': {'pipeline': rewired, 'useExisting': True}}
    result = await ts.start_task(
        request,
        MagicMock(),
        client_id='user-a',
        user_id='user-a',
        team_id='team-1',
        org_id='org-1',
        developer_id='acme',
    )
    assert result['reused'] is True and result['token'] == a.control_id


@pytest.mark.asyncio
async def test_concurrent_identical_launches_share_one_control(catalog, monkeypatch):
    """Two identical launches that pass the lookup together are one control: the second reads it again under the admission."""
    release = asyncio.Event()

    async def held_start(self):
        await release.wait()
        self.state = EngineState.STARTING
        self._confirm_running()

    monkeypatch.setattr(TaskEngine, 'start_task', held_start)
    ts = _server()
    arrivals: List[str] = []
    try_start_lock = ts._engines.try_start_lock

    async def counting(key):
        arrivals.append(key)
        return await try_start_lock(key)

    monkeypatch.setattr(ts._engines, 'try_start_lock', counting)

    # Another project of the same shape holds the engine's start gate while
    # the two identical launches pass the lookup (no control of theirs exists
    # yet): the first queues behind it in the gate, the second behind the
    # first in the pipe's admission; only then is the gate released
    holder = asyncio.ensure_future(_start(ts, _copy(), user='user-a'))
    launches = [asyncio.ensure_future(_start(ts, _pipeline(), user='user-a')) for _ in range(2)]
    while len(arrivals) < 2 or not any(gate.users >= 2 for gate in ts._engines._control_starts.values()):
        await asyncio.sleep(0)
    release.set()
    other, *controls = await asyncio.gather(holder, *launches)

    assert len({id(c) for c in controls}) == 1 and set(ts._task_control) == {other.key, controls[0].key}
    assert controls[0].task is other.task and other.task.holds == {other.key, controls[0].key}


@pytest.mark.asyncio
async def test_the_hosted_policy_holds_for_a_control_attaching_to_a_warm_engine(catalog, engines, monkeypatch):
    """A config the hosted policy refuses never holds an engine, warm or cold: the engine's own start is not the gate."""
    monkeypatch.setattr(task_engine, '_is_saas_engine', lambda: True)
    monkeypatch.setattr(
        task_engine,
        'saas_pipeline_violation',
        lambda pipeline, *args, **kwargs: (
            'stdio' if pipeline['components'][1]['config'].get('instructions') == ['stdio'] else None
        ),
    )
    ts = _server()
    a = await _start(ts, _pipeline(instructions=['Be brief.']), user='user-a')

    with pytest.raises(ValueError, match='stdio'):
        await _start(ts, _pipeline(instructions=['stdio']), user='user-a')
    assert list(ts._task_control) == [a.key] and a.task.holds == {a.key}


@pytest.mark.asyncio
async def test_the_deployment_index_names_the_kill_switch_targets(catalog, engines):
    """for_deployment lists the controls that resolved through a deployment; a removed control leaves it."""
    ts = _server()
    deployment = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='docBrain')
    run = await _start(ts, _pipeline(), user='', run_kind='deploy', owner_kind='team', deployment=deployment)
    dev = await _start(ts, _pipeline(), user='user-a')

    assert ts._task_control.for_deployment(deployment) == [run]
    assert ts._task_control.for_deployment(DeploymentRef(org_id='org-1', team_id='=team/team-2', project_id='x')) == []
    assert dev.deployment is None

    await ts.remove_task(run.key)
    assert ts._task_control.for_deployment(deployment) == []


@pytest.mark.asyncio
async def test_the_control_start_gate_serializes_and_is_dropped_when_empty():
    """Two starters of one control key run one after the other; the gate leaves the registry with them."""
    registry = EngineRegistry()
    order: List[str] = []

    async def starter(name):
        async with registry.control_start_lock('me.user-a.acme.docBrain.webhook_1'):
            order.append(f'{name}:in')
            await asyncio.sleep(0)
            order.append(f'{name}:out')

    await asyncio.gather(starter('a'), starter('b'))

    assert order == ['a:in', 'a:out', 'b:in', 'b:out']
    assert registry._control_starts == {}


@pytest.mark.asyncio
async def test_a_data_open_with_an_unknown_param_is_refused_before_the_engine(catalog, engines, serving):
    """The data path admits params by public name like submit() does; nothing reaches the engine."""
    ts = _server()
    control = await _start(ts, _pipeline(parameters={'tone': 'prompt_1.instructions'}))

    with pytest.raises(TaskError) as err:
        await DataCommands.on_rrext_process(
            _data_conn(ts, control), {'arguments': {'subcommand': 'open', 'params': {'nope': 'x'}}}
        )
    assert err.value.code == TaskError.PARAM_REJECTED
    TaskEngine._send_data.assert_not_awaited()

    response = await DataCommands.on_rrext_process(
        _data_conn(ts, control), {'arguments': {'subcommand': 'open', 'params': {'tone': 'dry'}}}
    )
    assert response == {'body': {'ok': True}}
    forwarded = TaskEngine._send_data.await_args.args[-1]
    # The admitted params ride the server's _caller, per node and by schema
    # path (plan 5.3); the public-name map never reaches the engine
    assert 'params' not in forwarded['arguments']
    assert forwarded['arguments']['_caller']['params'] == {'prompt_1': {'instructions': 'dry'}}


# =============================================================================
# THE OPERATOR'S STOP
# =============================================================================


def _conn(sys_permissions):
    conn = MagicMock()
    conn._account_info = AccountInfo(
        auth='rr_key',
        userId='ops-1',
        sysPermissions=sys_permissions,
        organization={'id': 'org-1', 'name': '', 'permissions': [], 'teams': [], 'developerId': 'acme'},
    )
    conn._server = MagicMock()
    conn._server.stop_engine = AsyncMock()
    conn.build_response = MagicMock(return_value={'type': 'response'})
    return conn


@pytest.mark.asyncio
@pytest.mark.parametrize('sys_permissions', [[], ['sys.app']])
async def test_engine_stop_of_a_shared_engine_requires_sys_admin(sys_permissions):
    """A key without an owner (a shared engine) is an operator's only."""
    conn = _conn(sys_permissions)
    with pytest.raises(PermissionError):
        await TaskCommands.on_rrext_engine_stop(conn, {'arguments': {'engineKey': 'abc'}})
    conn._server.stop_engine.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_owner_may_stop_the_engine_their_key_names(sys_permissions=()):
    """Plan 7.1: the owner stops their own (shape, owner) engine; another owner's is refused."""
    conn = _conn(list(sys_permissions))
    await TaskCommands.on_rrext_engine_stop(conn, {'arguments': {'engineKey': 'abc:ops-1', 'reason': 'gpu'}})
    conn._server.stop_engine.assert_awaited_once_with('abc:ops-1', 'gpu')

    conn.verify_team_permission = MagicMock(side_effect=PermissionError('no permissions for team'))
    with pytest.raises(PermissionError):
        await TaskCommands.on_rrext_engine_stop(conn, {'arguments': {'engineKey': 'abc:someone-else'}})
    conn.verify_team_permission.assert_called_once_with('someone-else', 'task.control')
    assert conn._server.stop_engine.await_count == 1


@pytest.mark.asyncio
async def test_a_team_member_with_task_control_may_stop_the_teams_engine():
    """A team-owned engine's key names the team: task.control on it is the owner case."""
    conn = _conn([])
    conn.verify_team_permission = MagicMock()
    await TaskCommands.on_rrext_engine_stop(conn, {'arguments': {'engineKey': 'abc:team-1'}})
    conn.verify_team_permission.assert_called_once_with('team-1', 'task.control')
    conn._server.stop_engine.assert_awaited_once_with('abc:team-1', 'ops')


@pytest.mark.asyncio
@pytest.mark.parametrize('sys_permissions', [['sys.admin'], ['internal']])
async def test_engine_stop_runs_for_operators(sys_permissions):
    """An operator's stop reaches the server with the key and the reason."""
    conn = _conn(sys_permissions)
    await TaskCommands.on_rrext_engine_stop(conn, {'arguments': {'engineKey': 'abc', 'reason': 'maintenance'}})
    conn._server.stop_engine.assert_awaited_once_with('abc', 'maintenance')


def _account(user_id):
    return AccountInfo(
        auth='rr_key',
        userId=user_id,
        devTeam='team-1',
        organization={
            'id': 'org-1',
            'name': '',
            'permissions': [],
            'teams': [{'id': 'team-1', 'name': '', 'permissions': ['task.control', 'task.data', 'task.monitor']}],
            'developerId': 'acme',
        },
    )


@pytest.mark.asyncio
async def test_every_holder_is_told_engine_unavailable_once(catalog, engines):
    """Each holder's next request gets TASK_ENGINE_UNAVAILABLE; the one after re-resolves."""
    ts = _server()
    a = await _start(ts, _pipeline(), user='user-a')
    b = await _start(ts, _copy(), user='user-a')
    key = a.task.engine_key

    await ts.stop_engine(key, 'maintenance')
    assert engines == [(a.task, 'maintenance')]

    for control, user in ((a, 'user-a'), (b, 'user-a')):
        with pytest.raises(TaskError) as told:
            await _attach(ts, control.address, _account(user), 'task.data')
        assert told.value.code == TaskError.ENGINE_UNAVAILABLE
        assert (told.value.engineKey, told.value.reason) == (key, 'maintenance')

        with pytest.raises(TaskError) as again:
            await _attach(ts, control.address, _account(user), 'task.data')
        assert again.value.code == TaskError.NOT_REGISTERED


@pytest.mark.asyncio
async def test_stopping_an_unknown_engine_says_so():
    ts = _server()
    with pytest.raises(TaskError) as err:
        await ts.stop_engine('nope')
    assert err.value.code == TaskError.NOT_REGISTERED


# =============================================================================
# A STOP ITS RUNTIME DID NOT TAKE
# =============================================================================


@pytest.fixture
def unkillable(monkeypatch):
    """Engines that start as ``engines`` do, in a container whose runtime refuses every stop signal.

    The real ``stop_task`` runs with its waits cut short: it gives up, the
    engine stays stopping, and its launch runs on (``returncode`` None) until
    a test ends it. Returns the engines started, in order.
    """
    started: List[TaskEngine] = []

    async def runs_on():
        await asyncio.Event().wait()

    async def start(self):
        # The subprocess reports its service up at once; docker wait never answers
        self.state = EngineState.STARTING
        self._confirm_running()
        self._launch = MagicMock(
            returncode=None,
            lost=None,
            ended_before_kill=False,
            wait=AsyncMock(side_effect=runs_on),
            cleanup=AsyncMock(),
        )
        started.append(self)

    monkeypatch.setattr(TaskEngine, 'start_task', start)
    monkeypatch.setattr(task_engine, 'CONST_CANCEL_WAIT_TIMEOUT_SECONDS', 0.01)
    monkeypatch.setattr(task_engine, 'CONST_STOP_WAIT_TIMEOUT', 0.05)
    monkeypatch.setattr(task_engine, 'warning', MagicMock())
    monkeypatch.setattr(task_server, 'CONST_TEARDOWN_WAIT_TIMEOUT', 0.01)
    return started


async def _stop_left_running(ts, control) -> TaskEngine:
    """The user's terminate of ``control``, which its runtime does not take: the engine is left running."""
    engine = control.task
    await asyncio.wait_for(ts.stop_task(control.key), timeout=5)
    assert engine.left_running and engine._launch.kill.call_count == 1
    return engine


# =============================================================================
# THE SERVER'S STOP (#4532)
# =============================================================================


@pytest.fixture
def pending(engines, monkeypatch):
    """Engines whose start waits, as for a pod in Pending, until a stop ends it; ``slow`` turns that on."""
    state = SimpleNamespace(slow=False, starting=[], stopped=engines, reached=asyncio.Event())
    start_at_once, record_stop = TaskEngine.start_task, TaskEngine.stop_task

    async def start(self):
        if not state.slow:
            return await start_at_once(self)
        self.state = EngineState.STARTING
        self.stop_came = asyncio.Event()
        state.starting.append(self)
        state.reached.set()
        await self.stop_came.wait()
        raise self._stopped_before_start()

    async def stop(self, reason='user', graceful=False):
        await record_stop(self, reason, graceful)
        if self in state.starting:
            self.stop_came.set()

    monkeypatch.setattr(TaskEngine, 'start_task', start)
    monkeypatch.setattr(TaskEngine, 'stop_task', stop)
    return state


async def _until_starting(state, count) -> None:
    """Wait until ``count`` engines are starting."""
    while len(state.starting) < count:
        state.reached.clear()
        await asyncio.wait_for(state.reached.wait(), timeout=5)


@pytest.mark.asyncio
async def test_the_servers_stop_ends_every_start_in_flight_and_leaves_running_engines(catalog, pending):
    """Two starts wait for their pods as the server's stop begins: both end at once; the engine that runs is left."""
    ts = _server()
    running = await _start(ts, _pipeline(), user='user-a')
    pending.slow = True
    starts = [
        asyncio.ensure_future(_start(ts, _listener(project_id=f'listener{n}'), user=f'user-{n}')) for n in range(2)
    ]
    await _until_starting(pending, 2)
    assert len(ts._engines) == 3

    stops = ts.stop_starts()
    # The server waits for these before it exits, and its shutdown cancels none of them
    assert len(stops) == 2 and not ts._release_tasks & set(stops)
    # The hook asks again: no engine is stopped twice
    await asyncio.sleep(0)
    ts.stop_starts()
    ended = await asyncio.wait_for(asyncio.gather(*starts, return_exceptions=True), timeout=5)

    assert [(error.code, error.reason) for error in ended] == [(TaskError.ENGINE_UNAVAILABLE, 'shutdown')] * 2
    assert sorted(pending.stopped, key=lambda stop: stop[0].engine_key) == sorted(
        ((engine, 'shutdown') for engine in pending.starting), key=lambda stop: stop[0].engine_key
    )
    assert list(ts._engines.values()) == [running.task] and running.engine_state == 'running'


@pytest.mark.asyncio
async def test_the_servers_stop_of_a_start_lasts_until_its_teardown_is_through(catalog, pending, monkeypatch):
    """A second Ctrl+C exits once these stops are done: the run log is closed after the engine reads stopped."""
    ts = _server()
    closing, closed = asyncio.Event(), asyncio.Event()

    async def close_the_log(self):
        closing.set()
        await closed.wait()

    monkeypatch.setattr(TaskEngine, 'wait_terminated', close_the_log)
    pending.slow = True
    start = asyncio.ensure_future(_start(ts, _listener(), user='user-a'))
    await _until_starting(pending, 1)

    (stop,) = ts.stop_starts()
    waited = asyncio.ensure_future(closing.wait())
    await asyncio.wait({stop, waited}, timeout=5, return_when=asyncio.FIRST_COMPLETED)
    assert waited.done() and not stop.done()

    closed.set()
    await asyncio.wait_for(asyncio.gather(stop, start, return_exceptions=True), timeout=5)
    assert stop.done() and stop.exception() is None


@pytest.mark.asyncio
@pytest.mark.parametrize('meanwhile', [EngineState.RUNNING, EngineState.STOPPING])
async def test_the_servers_stop_of_a_start_reads_the_engine_again_before_it_stops_it(
    catalog, pending, monkeypatch, meanwhile
):
    """Between the sweep and its stop the engine confirms running, and is left, or another stop takes it."""
    ts = _server()
    ended = asyncio.Event()
    monkeypatch.setattr(TaskEngine, 'wait_terminated', lambda self: ended.wait())
    pending.slow = True
    start = asyncio.ensure_future(_start(ts, _listener(), user='user-a'))
    await _until_starting(pending, 1)
    (engine,) = pending.starting

    (stop,) = ts.stop_starts()
    engine.state = meanwhile
    for _ in range(3):
        await asyncio.sleep(0)

    # The one another stop took is waited for until its teardown is through
    assert pending.stopped == [] and stop.done() is (meanwhile is EngineState.RUNNING)
    ended.set()
    engine.stop_came.set()
    await asyncio.wait_for(asyncio.gather(stop, start, return_exceptions=True), timeout=5)


@pytest.mark.asyncio
async def test_a_start_another_stop_ended_is_waited_for_and_keeps_that_stops_reason(catalog, pending, monkeypatch):
    """A user stopped the start just before the server stops: the exit waits until it is undone and its log closed."""
    ts = _server()
    running = await _start(ts, _pipeline(), user='user-a')
    pending.slow = True
    start = asyncio.ensure_future(_start(ts, _listener(), user='user-a'))
    await _until_starting(pending, 1)
    (engine,) = pending.starting
    undone = asyncio.Event()
    monkeypatch.setattr(TaskEngine, 'wait_terminated', lambda self: undone.wait())

    # Both stops are through, the teardowns are not; the engine that ran has no start to undo
    await ts._stop_engine_now(engine, 'user')
    await ts._stop_engine_now(running.task, 'user')

    (waited,) = ts.stop_starts()
    await asyncio.sleep(0)
    assert not waited.done() and waited not in ts._release_tasks
    undone.set()
    await asyncio.wait_for(asyncio.gather(waited, start, return_exceptions=True), timeout=5)
    assert pending.stopped == [(engine, 'user'), (running.task, 'user')]


@pytest.mark.asyncio
async def test_the_servers_stop_cancels_a_pending_listener_restart(catalog, engines):
    """A listener restart still waiting out its backoff would be one more start for the stop to wait for."""
    ts = _server()
    restart = asyncio.ensure_future(asyncio.Event().wait())
    ts._restart_tasks.add(restart)

    ts.stop_starts()
    assert restart.cancelling() == 1

    # The hook and the shutdown ask again: a second cancel would cut short the teardown the first one began
    ts.stop_listener_restarts()
    assert restart.cancelling() == 1
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(restart, timeout=5)
    assert ts.is_stopping()


@pytest.mark.asyncio
async def test_a_stopping_server_starts_no_engine(catalog, engines):
    """A start that arrives once the server was told to exit builds nothing; one that needs no engine is served."""
    ts = _server()
    ts._server.server = SimpleNamespace(should_exit=False)
    running = await _start(ts, _pipeline(), user='user-a')
    ts._server.server.should_exit = True

    with pytest.raises(TaskError) as refused:
        await _start(ts, _listener(), user='user-a')
    assert (refused.value.code, refused.value.reason) == (TaskError.ENGINE_UNAVAILABLE, 'shutdown')
    assert 'server is stopping' in str(refused.value) and refused.value.address
    assert list(ts._engines.values()) == [running.task] and list(ts._task_control) == [running.key]

    # The same shape for another caller: the engine that runs is shared, as before
    joined = await _start(ts, _copy(), user='user-b')
    assert joined.task is running.task


@pytest.mark.asyncio
async def test_a_start_behind_one_the_servers_stop_ended_starts_nothing(catalog, pending):
    """Two callers start one shape, the second waiting for the first's start: the stop ends the first, and the second
    does not start the engine again.
    """
    ts = _server()
    ts._server.server = SimpleNamespace(should_exit=False)
    pending.slow = True
    first = asyncio.ensure_future(_start(ts, _pipeline(), user='user-a'))
    await _until_starting(pending, 1)
    second = asyncio.ensure_future(_start(ts, _copy(), user='user-b'))
    (gate,) = ts._engines._starts.values()

    async def until_second_waits():
        while gate.users < 2:
            await asyncio.sleep(0)

    await asyncio.wait_for(until_second_waits(), timeout=5)

    ts._server.server.should_exit = True
    ts.stop_starts()
    ended, refused = await asyncio.wait_for(asyncio.gather(first, second, return_exceptions=True), timeout=5)

    assert {(error.code, error.reason) for error in (ended, refused)} == {(TaskError.ENGINE_UNAVAILABLE, 'shutdown')}
    assert len(pending.starting) == 1 and dict(ts._engines) == {}


def _listener(**kwargs):
    """A self-driven shape: the prompt as the entry source (no door classType), as a listener's."""
    return {**_pipeline(**kwargs), 'source': 'prompt_1'}


async def _give_up(clock, stop) -> None:
    """Move the clock past the stop's bound until it gives up; its TERM and KILL waits are real but short."""

    async def until_done():
        while not stop.done():
            clock.advance(task_engine.CONST_STOP_WAIT_TIMEOUT)
            await asyncio.sleep(0.01)
        await stop

    await asyncio.wait_for(until_done(), timeout=5)


@pytest.mark.asyncio
async def test_a_start_beside_an_engine_left_running_is_refused(catalog, unkillable):
    """Run a listener, stop it (docker refuses the kill), run it again: no second engine of the key takes its input."""
    ts = _server()
    first = await _start(ts, _listener(), user='user-a')
    engine = await _stop_left_running(ts, first)

    with pytest.raises(TaskError) as refused:
        await _start(ts, _listener(), user='user-a')

    assert (refused.value.code, refused.value.reason) == (TaskError.ENGINE_UNAVAILABLE, 'stopping')
    assert refused.value.engineKey == engine.engine_key and 'still runs' in str(refused.value)
    assert refused.value.address == first.address
    assert unkillable == [engine]
    assert ts._engines[engine.engine_key] is engine
    assert list(ts._task_control) == [first.key]


#: A Play of a listener's run: the same shape, and a changed one
_PLAYS = [
    pytest.param(_listener(instructions='second draft'), id='same_shape'),
    # The tool is fed by the prompt: a component nothing feeds is outside the engine's shape
    pytest.param(
        _listener(
            extra={
                'id': 'tool_1',
                'provider': 'rocketride.local_tool',
                'config': {},
                'input': [{'lane': 'text', 'from': 'prompt_1'}],
            }
        ),
        id='changed_shape',
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize('pipeline', _PLAYS)
async def test_a_restart_over_an_engine_left_running_is_refused_and_keeps_its_predecessor(
    catalog, unkillable, pipeline
):
    """
    Play on a run whose terminate its runtime did not take: the successor is refused, the predecessor stays as it was.

    The terminate's wait for the teardown ran out too, so the run stays marked stopping: the mark refuses the Play
    (TASK_STOPPED) before the engine left running would.
    """
    ts = _server()
    first = await _start(ts, _listener(), user='user-a')
    engine = await _stop_left_running(ts, first)

    conn = MagicMock()
    conn._account_info = _account('user-a')
    with pytest.raises(TaskError) as refused:
        await ts.restart_task({'arguments': {'token': first.control_id, 'pipeline': pipeline}}, conn=conn)

    assert refused.value.code == TaskError.STOPPED and first.stopping == 1
    assert unkillable == [engine]
    assert ts._task_control[first.key] is first and not first.restarting
    assert first.task is engine and engine.holds == {first.key}


@pytest.mark.asyncio
@pytest.mark.parametrize('pipeline', _PLAYS)
async def test_a_restart_over_an_engine_its_inactivity_stop_left_running_is_refused_and_keeps_its_predecessor(
    catalog, unkillable, clock, pipeline
):
    """
    Play on a run whose inactivity stop its runtime did not take: nothing marks the run stopping, and the engine
    left running refuses the successor; the predecessor stays as it was.
    """
    ts = _server()
    first = await _start(ts, _listener(), user='user-a', ttl=24 * 3600)
    engine = first.task
    await _idle_out(ts, clock)
    await _give_up(clock, next(iter(ts._ttl_stops)))
    assert engine.left_running and not first.dormant and not first.stopping

    conn = MagicMock()
    conn._account_info = _account('user-a')
    with pytest.raises(TaskError) as refused:
        await ts.restart_task({'arguments': {'token': first.control_id, 'pipeline': pipeline}}, conn=conn)

    assert (refused.value.code, refused.value.reason) == (TaskError.ENGINE_UNAVAILABLE, 'stopping')
    assert unkillable == [engine]
    assert ts._task_control[first.key] is first and not first.restarting
    assert first.task is engine and engine.holds == {first.key}


async def _played_during_its_inactivity_stop(ts, clock):
    """
    A listener's run whose inactivity stop its runtime does not take, Played while that stop still signals.

    The Play moves the run to a new engine of the same shape, keyed by the
    same control (R199): the run's own key, which no other control reaches.
    Returns the control, the engine being stopped and its stop.
    """
    control = await _start(ts, _listener(), user='user-a', ttl=24 * 3600)
    old = control.task
    await _idle_out(ts, clock)
    stopping = next(iter(ts._ttl_stops))

    conn = MagicMock()
    conn._account_info = _account('user-a')
    await ts.restart_task({'arguments': {'token': control.control_id, 'pipeline': _listener()}}, conn=conn)
    assert control.moved and control.spec_engine_key == old.engine_key
    assert not stopping.done() and old.engine_key not in ts._engines
    return control, old, stopping


@pytest.mark.asyncio
@pytest.mark.parametrize('newer', ['live', 'left_running', 'finished', 'ending'])
async def test_an_engine_left_running_takes_its_key_back_unless_another_serves_it(catalog, unkillable, clock, newer):
    """
    The Play's next request starts a new engine of the run's key while the old
    one's stop still signals; at the give-up the old engine takes the key back
    unless the new one still serves or was left running too.
    """
    ts = _server()
    control, old, stopping = await _played_during_its_inactivity_stop(ts, clock)
    new = await asyncio.wait_for(ts.ensure_engine(control), timeout=5)
    assert new is not old and new.engine_key == old.engine_key
    if newer == 'left_running':
        new.state = EngineState.STOPPING  # its own stop gave up too
        new._gave_up = True
        assert new.left_running
    elif newer == 'finished':
        new._launch.returncode = 0
        await asyncio.wait_for(_crash(new, exit_code=0), timeout=5)  # a clean end: Completed, not dormant
        assert new.state is EngineState.STOPPED and not new.dormant_reason
    elif newer == 'ending':
        new.state = EngineState.STOPPING  # its own teardown runs
    assert ts._engines[old.engine_key] is new  # still in the pool

    await _give_up(clock, stopping)

    assert old.left_running
    assert ts._engines[old.engine_key] is (new if newer in ('live', 'left_running') else old)


@pytest.mark.asyncio
@pytest.mark.parametrize('end', ['exit_code', 'teardown_without_one'])
async def test_once_the_launch_left_running_ends_the_key_starts_again(catalog, unkillable, end):
    """
    The container ended (its exit code, before the teardown), or the teardown
    ended without one: a start builds anew.
    """
    ts = _server()
    engine = await _stop_left_running(ts, await _start(ts, _listener(), user='user-a'))
    if end == 'exit_code':
        engine._launch.returncode = 137
        assert engine.state is EngineState.STOPPING
    else:
        await asyncio.wait_for(engine._terminated(), timeout=5)
        assert engine.is_task_complete() and engine._launch.returncode is None

    again = await _start(ts, _listener(), user='user-a')

    assert again.task is not engine and unkillable == [engine, again.task]


@pytest.mark.asyncio
@pytest.mark.parametrize('later', ['terminate', 'operator'])
async def test_a_later_stop_signals_an_engine_left_running_again_and_holds_its_key_meanwhile(
    catalog, unkillable, monkeypatch, later
):
    """
    The run's terminate or rrext_engine_stop signals it again; no start slips
    in while it waits; once it ends it leaves the pool.
    """
    ts = _server()
    first = await _start(ts, _listener(), user='user-a')
    engine = await _stop_left_running(ts, first)
    monkeypatch.setattr(task_engine, 'CONST_STOP_WAIT_TIMEOUT', 60)
    again = asyncio.ensure_future(
        ts.stop_task(first.key) if later == 'terminate' else ts.stop_engine(engine.engine_key, 'ops')
    )
    await asyncio.wait({again}, timeout=0)
    assert engine._launch.terminate.call_count == 2
    assert ts._engines.get(engine.engine_key) is engine

    with pytest.raises(TaskError) as refused:
        await _start(ts, _listener(), user='user-a')
    assert refused.value.reason == 'stopping' and unkillable == [engine]

    engine._launch.returncode = 137  # the signals are taken at last
    await asyncio.wait_for(engine._terminated(), timeout=5)  # its teardown ends the stop
    await asyncio.wait_for(again, timeout=5)
    assert engine.engine_key not in ts._engines


@pytest.mark.asyncio
@pytest.mark.parametrize('rung', ['sent', 'public'])
async def test_a_door_engine_left_running_does_not_hold_its_key(catalog, unkillable, rung):
    """
    A webhook's requests reach only the engine their control holds: the next
    start, a sent pipeline's or any org's on a published rung, builds anew.
    """
    ts = _server()
    if rung == 'sent':
        first = await _start(ts, _pipeline(), user='user-a')
    else:
        first = await _publish(ts, _pipeline(), user='user-a', org='org-a')
    engine = await _stop_left_running(ts, first)

    if rung == 'sent':
        again = await _start(ts, _pipeline(), user='user-a')
    else:
        again = await _publish(ts, _pipeline(), user='user-b', org='org-b')

    assert again.task is not engine and ts._engines[engine.engine_key] is again.task
    assert unkillable == [engine, again.task]


@pytest.mark.asyncio
@pytest.mark.parametrize('dormant', ['moved', 'crashed'])
async def test_a_dormant_control_stays_dormant_while_the_engine_of_its_key_is_left_running(
    catalog, unkillable, clock, dormant
):
    """
    The run waits for its next request: moved by the Play, or on the new engine
    that crashed. Its stop gave up meanwhile and the old engine took the key
    back: the request is refused, and the run stays dormant for the next one.
    """
    ts = _server()
    control, old, stopping = await _played_during_its_inactivity_stop(ts, clock)
    held = old
    if dormant == 'crashed':
        held = await asyncio.wait_for(ts.ensure_engine(control), timeout=5)
        held._launch.returncode = 139
        await asyncio.wait_for(_crash(held), timeout=5)
        assert held.dormant_reason == 'crash'
    await _give_up(clock, stopping)
    assert control.dormant and old.left_running and ts._engines[old.engine_key] is old

    with pytest.raises(TaskError) as refused:
        await asyncio.wait_for(ts.ensure_engine(control), timeout=5)

    assert (refused.value.code, refused.value.reason) == (TaskError.ENGINE_UNAVAILABLE, 'stopping')
    assert refused.value.engineKey == old.engine_key and refused.value.address == control.address
    assert control.dormant and control.task is held and ts._engines[old.engine_key] is old
    assert unkillable == ([old] if held is old else [old, held])


@pytest.mark.asyncio
@pytest.mark.parametrize('reason', ['ttl', 'user'])
async def test_the_last_stop_after_an_inactivity_stop_gave_up_leaves_no_control_dormant(
    catalog, unkillable, clock, members, reason
):
    """A deploy control whose engine's inactivity stop gave up is not left dormant by its own last stop."""
    ts = _server()
    deployment = DeploymentRef(org_id='org-1', team_id='=user/user-a', project_id='docBrain')
    control = await _start(
        ts, _pipeline(), user='user-a', run_kind='deploy', owner_kind='user', deployment=deployment, ttl=24 * 3600
    )
    engine = control.task

    clock.advance(CONST_ENGINE_IDLE_TTL)
    await ts._ttl_cycle()
    await _give_up(clock, next(iter(ts._ttl_stops)))
    assert engine.left_running and engine.dormant_reason == 'ttl'

    stop = asyncio.ensure_future(ts.stop_task(control.key, reason=reason))
    await asyncio.wait({stop}, timeout=0)
    assert engine._launch.terminate.call_count == 2 and not stop.done()
    engine._launch.returncode = 137  # the signals are taken this time
    await asyncio.wait_for(engine._terminated(), timeout=5)
    await asyncio.wait_for(stop, timeout=5)

    assert engine.state is EngineState.STOPPED and not control.dormant


# =============================================================================
# THE TASK FILE
# =============================================================================


def _engine(*, shared, pipeline, server=None):
    return TaskEngine(
        server=server or MagicMock(),
        id='acme.docBrain.webhook_1',
        project_id='docBrain',
        source='webhook_1',
        engine_key='hash-1' if shared else 'hash-1:user-a',
        address='acme.docBrain.webhook_1',
        pipeline=pipeline,
        shared=shared,
        threads=8,
        trace_level='none' if shared else 'full',
        client_id='' if shared else 'user-a',
        team_id='team-1',
        org_id='org-1',
    )


def test_build_task_round_trips_parameters_and_names_the_engine(monkeypatch, tmp_path):
    """The task file carries the parameters map and the engine key as taskId, never the address."""
    monkeypatch.setattr(task_engine, 'CONST_TASK_DATA_PATH', str(tmp_path))
    parameters = {'tone': 'prompt_1.instructions'}
    pipeline = _pipeline(parameters=parameters)
    engine = _engine(shared=False, pipeline=pipeline)

    task = engine._build_task(pipeline)

    assert task['config']['pipeline']['parameters'] == parameters
    assert task['taskId'] == 'hash-1:user-a'
    assert 'acme.docBrain' not in task['taskId']
    assert task['config']['threadCount'] == 8
    assert task['config']['pipelineTraceLevel'] == 'full'


@pytest.mark.asyncio
async def test_the_open_config_follows_the_task_files_component_order(catalog, engines, monkeypatch, tmp_path):
    """One stack order (engine_key.stack_order): a spec listing its components out of that order still gets
    _caller.config[i] for the component the engine finds at pipeline.components[i] of the task file.
    """
    monkeypatch.setattr(task_engine, 'CONST_TASK_DATA_PATH', str(tmp_path))
    ts = _server()
    reversed_spec = _pipeline(instructions=['dry'])
    reversed_spec['components'].reverse()
    assert [c['id'] for c in reversed_spec['components']] == ['prompt_1', 'webhook_1']

    control = await _start(ts, reversed_spec, user='user-a')
    written = control.task._build_task(control.pipeline)['config']['pipeline']['components']

    # The stack order is the engine's canonical walk where the engine has the
    # binding (C.23), the id order otherwise; never the order the spec lists
    order = [c['id'] for c in stack_order(reversed_spec['components'], pipeline_stack(reversed_spec, 'webhook_1'))]
    assert [c['id'] for c in written] == order
    assert all(c['config'] == {} for c in written)
    config = control.caller_config()
    assert config == control.config and len(config) == len(written)
    # Index i is the same component in both: the prompt's stored config carries the instructions, the webhook's is empty
    assert dict(zip(order, config)) == {'prompt_1': {'instructions': ['dry']}, 'webhook_1': {}}
    # Another control of the same owner listing the components the other way round shares the engine and
    # indexes its config the same way
    other = await _start(ts, _pipeline(project_id='docBrainCopy', instructions=['wet']), user='user-a')
    assert other.task is control.task
    assert dict(zip(order, other.caller_config())) == {'prompt_1': {'instructions': ['wet']}, 'webhook_1': {}}


def test_the_task_file_carries_no_trace_epoch(monkeypatch, tmp_path):
    """The engine's trace counter is a bare per-launch uint64; the launch is named by EaaS, never seeded into the engine (plan 7.4)."""
    monkeypatch.setattr(task_engine, 'CONST_TASK_DATA_PATH', str(tmp_path))
    ts = _server()
    pipeline = _pipeline()

    task = _engine(shared=False, pipeline=pipeline, server=ts)._build_task(pipeline)

    assert 'traceEpoch' not in task['config']


def test_every_launch_gets_its_own_engine_id_and_the_wire_trace_id_names_it():
    """The server mints one engine id per launch; a trace counter leaves as `{nodeId}.{engineId}.{traceId}`."""
    ts = _server()
    first = _engine(shared=False, pipeline=_pipeline(), server=ts)
    second = _engine(shared=True, pipeline=_pipeline(), server=ts)
    first.engine_id = ts.next_engine_id()
    second.engine_id = ts.next_engine_id()

    assert (first.engine_id, second.engine_id) == (1, 2)
    assert first.trace_ref(7) == '1.1.7'
    assert second.trace_ref(7) == '1.2.7'

    # A restart is a new launch: the same engine, a new id, so the old ids never alias the new ones
    first.engine_id = ts.next_engine_id()
    assert first.trace_ref(7) == '1.3.7'


def test_no_engine_names_a_user(monkeypatch, tmp_path):
    """S13, plan 5.7: no task file names an identity or a storage anchor, shared or private."""
    monkeypatch.setattr(task_engine, 'CONST_TASK_DATA_PATH', str(tmp_path))
    pipeline = _pipeline()

    shared = _engine(shared=True, pipeline=pipeline)._build_task(pipeline)
    private = _engine(shared=False, pipeline=pipeline)._build_task(pipeline)

    assert shared['config']['pipelineTraceLevel'] == 'none'
    for task_file in (shared, private):
        assert 'identity' not in task_file and 'storage' not in task_file


def _written(engine, pipeline=None):
    """Each component's config as ``engine``'s task file writes it, by id."""
    task = engine._build_task(pipeline or engine._pipeline)
    return {component['id']: component['config'] for component in task['config']['pipeline']['components']}


@pytest.mark.asyncio
async def test_only_a_self_driven_engines_task_file_carries_config(catalog, engines, monkeypatch, tmp_path):
    """R57: a scan or a listener gets no open for its own work, so its engine's file carries its one control's config.

    Every other engine keeps C.22: an isolated engine of a request source, and a
    shared engine, write the shape with empty configs; each binding's open
    carries its control's.
    """
    monkeypatch.setattr(task_engine, 'CONST_TASK_DATA_PATH', str(tmp_path))
    ts = _server()
    private = await _start(ts, _pipeline(instructions=['dry']), user='user-a', args=['--isolated'])
    shared = await _publish(ts, _pipeline(instructions=['dry']), user='user-b')
    scan = await _start(ts, _pipeline(project_id='scanOne', instructions=['dry']), user='user-a', source='prompt_1')
    assert not private.task.self_driven and not private.task.shared
    assert shared.task.shared and not shared.task.self_driven
    assert scan.task.self_driven and scan.task.holds == {scan.key}

    for control in (private, shared):
        assert all(config == {} for config in _written(control.task).values())
    assert _written(scan.task) == {'prompt_1': {'instructions': ['dry']}, 'webhook_1': {}}
    assert _written(scan.task) == scan.caller_config_by_id()

    # The digest of what it wrote is kept for a restart or a join to compare with (R284); no other engine keeps one
    assert scan.task.started_config == written_config_digest(scan.caller_config_by_id())
    assert private.task.started_config is None and shared.task.started_config is None


@pytest.mark.asyncio
async def test_a_self_driven_engine_that_cannot_name_its_one_control_refuses_to_write(
    catalog, engines, monkeypatch, tmp_path
):
    """MUST 1 (R57): the writer proves the engine is ONE control's, from its key, its holds and the registry, or refuses.

    It never writes a control's config into an engine that control is not
    alone on (another control's work would run on it), and never falls back
    to an empty config (a scan would find nothing, a listener run unconfigured).
    """
    monkeypatch.setattr(task_engine, 'CONST_TASK_DATA_PATH', str(tmp_path))
    ts = _server()
    scan = await _start(ts, _pipeline(instructions=['dry']), user='user-a', source='prompt_1')
    engine = scan.task
    other = '=control/' + 'f' * 32

    # The key names its one control, and that control alone holds it: written
    assert key_control(engine.engine_key) == scan.control_id.rpartition('/')[2]
    assert _written(engine)['prompt_1'] == {'instructions': ['dry']}

    # Two holds
    engine._holds[other] = True
    with pytest.raises(RuntimeError, match='held by 2 controls, not one'):
        engine._build_task(engine._pipeline)

    # One hold, but not the control the key names
    engine._holds = {other: True}
    with pytest.raises(RuntimeError, match='held by a control its key does not name'):
        engine._build_task(engine._pipeline)

    # No hold at all
    engine._holds = {}
    with pytest.raises(RuntimeError, match='held by 0 controls, not one'):
        engine._build_task(engine._pipeline)

    # The named control holds it, but is not registered
    engine._holds = {scan.key: True}
    del ts._task_control[scan.key]
    with pytest.raises(RuntimeError, match='held by a control that is not registered'):
        engine._build_task(engine._pipeline)
    ts._task_control[scan.key] = scan

    # The engine runs a component the control's spec does not have
    extra = copy.deepcopy(engine._pipeline)
    extra['components'].append({'id': 'zz_extra', 'provider': 'rocketride.prompt', 'config': {}})
    with pytest.raises(RuntimeError, match=r"components its control's spec does not have as they are \(zz_extra\)"):
        engine._build_task(extra)

    # The engine runs a component of the control's id but another provider
    swapped = copy.deepcopy(engine._pipeline)
    next(c for c in swapped['components'] if c['id'] == 'webhook_1')['provider'] = 'rocketride.local_tool'
    with pytest.raises(RuntimeError, match=r'does not have as they are \(webhook_1\)'):
        engine._build_task(swapped)

    # A key that names no control (a self-driven engine keyed by its owner alone, or a bare shared key)
    for key in ('hash-1:user-a', 'hash-1'):
        engine.engine_key = key
        with pytest.raises(RuntimeError, match='names no control in its key'):
            engine._build_task(engine._pipeline)

    # Every refusal says what the start refused and why, and is logged with the engine
    with pytest.raises(RuntimeError, match=r"^Refusing to run: the source's engine .* no configuration to run on$"):
        engine._build_task(engine._pipeline)


def test_an_engine_key_names_its_control_only_when_its_source_drives_itself():
    """``key_control`` reads the 32 hex a self-driven source's key carries; every other key names none."""
    listener = engine_content(_pipeline(), 'prompt_1', component_facts)
    keyed = listener.key(owner_id='user-a', control_id='=control/' + 'a' * 32)
    assert key_control(keyed) == 'a' * 32

    door = engine_content(_pipeline(), 'webhook_1', component_facts)
    assert key_control(door.key(owner_id='user-a', isolated=True, control_id='=control/' + 'a' * 32)) == ''
    assert key_control(door.key(owner_id='user-a')) == ''
    assert key_control('') == key_control('hash~' + 'a' * 32) == ''


@pytest.mark.asyncio
async def test_start_task_builds_an_owner_qualified_engine_and_lists_a_requests_env_as_ignored(catalog, engines):
    """An isolated engine is its caller's (client id, trace level); an ``env`` the call sends fills and refuses nothing."""
    ts = _server()
    request = {
        'command': 'execute',
        'arguments': {
            'pipeline': _pipeline(),
            'pipelineTraceLevel': 'full',
            'env': {'ROCKETRIDE_MINE': 'x'},
            'args': ['--isolated'],
        },
    }
    result = await ts.start_task(
        request,
        MagicMock(),
        client_id='user-a',
        user_id='user-a',
        team_id='team-1',
        org_id='org-1',
        developer_id='acme',
    )
    (control,) = ts._task_control.values()
    engine = control.task

    assert not engine.shared and engine.client_id == 'user-a'
    assert engine._pipelineTraceLevel == 'full' and control.trace_level == 'full'
    # The env is listed, never applied: neither the control nor its engine keeps one
    assert result['converged'] == 'started' and result['ignored'] == ['env']
    assert not hasattr(control, 'env') and not hasattr(engine, 'env')
    assert 'ROCKETRIDE_MINE' not in str(engine._build_task(engine._pipeline))


def test_metrics_accumulate_per_trace_for_their_own_control():
    """Per-trace accumulators attribute each request tree to one control, for life."""
    from ai.modules.task.task_metrics import TaskMetrics

    metrics = TaskMetrics.__new__(TaskMetrics)
    metrics.traces = {}
    usage = metrics.trace(7, 'dev.user-a.acme.docBrain.webhook_1')
    assert metrics.trace(7, 'dev.user-a.acme.docBrain.webhook_1') is usage
    with pytest.raises(ValueError):
        metrics.trace(7, 'dev.user-b.acme.docBrain.webhook_1')


# =============================================================================
# THE RESOLVER: RUNGS, PUBLISHED STARTS AND THE INDEX (plan 3.2, 14 Step 3)
# =============================================================================

ADDRESS = 'acme.docBrain.webhook_1'


class _Deployments:
    """
    The account's deployment surface, in memory: deployments by audience
    (``=user/<uid>``, ``=team/<tid>``), review states, public publications,
    artifacts and developer ids.
    """

    def __init__(self) -> None:
        self.capabilities = ()
        self.deployments: Dict[tuple, Dict[str, Any]] = {}
        self.states: Dict[tuple, str] = {}
        self.publics: Dict[tuple, Dict[str, Any]] = {}
        self.artifacts: Dict[tuple, Dict[str, Any]] = {}
        self.developer_orgs = {'acme': 'org-1'}

    def platform_org_id(self):
        """The org the platform's seeds are under: none is seeded here, so no node resolves from it."""
        return 'local'

    async def publish_get(self, org_id, kind, app_id, audience):
        """One publish binding: none in memory (a run with no caller asks the public binding of each node)."""
        return None

    async def check_spend(self, org_id):
        """No balance in memory: the org may always open a pipe."""
        return None

    async def spend_allow_seconds(self, org_id):
        """No balance to run out of: the server looks at the org again after its longest wait."""
        return CONST_SPEND_ALLOW_MAX_SECONDS

    async def concurrency_limit(self, org_id):
        """No plan in memory: no limit on the org's active controls."""
        return None

    async def is_org_member(self, org_id, user_id):
        """Every person is a member here: a personal publication's run with no person runs."""
        return True

    def deploy(
        self,
        slot,
        *,
        org='org-1',
        version=1,
        state='enabled',
        billing='team-1',
        review='ready',
        pipeline=None,
        project='docBrain',
    ):
        # ``project`` is the SHORT id the file carries; the rows are keyed by
        # the registry name the deploy door stores, ``developerId.pipeId``
        name = f'acme.{project}'
        self.deployments[(org, slot, name)] = {
            'teamId': slot,
            'version': version,
            'state': state,
            'billingTeamId': billing,
        }
        self.states[(org, name, version)] = review
        self.artifacts[(org, name, version)] = pipeline or _pipeline(project_id=project)

    def publish(self, *, org='org-1', version=1, state='enabled', review='ready'):
        self.publics[(org, 'acme.docBrain')] = {'version': version, 'state': state, 'artifactState': review}
        self.states[(org, 'acme.docBrain', version)] = review
        self.artifacts[(org, 'acme.docBrain', version)] = _pipeline()

    async def deployments_get(self, org_id, team_id, project_id):
        return self.deployments.get((org_id, team_id, project_id))

    async def deployments_versions(self, org_id, project_id):
        return [
            {'version': version, 'kind': 'pipe', 'state': state}
            for (org, pipe, version), state in self.states.items()
            if (org, pipe) == (org_id, project_id)
        ]

    async def publish_of_app(self, org_id, kind, app_id):
        # THE row source (plan 10.1): every live publish row of the project
        # from the one publish table — the team and personal pointers and the
        # public row alike, each with its audience and the review state of
        # the version it points at
        if kind == 'node':
            # This rail holds no node: a start that asks for the rows of a node its pipeline names finds none
            return []
        assert kind == 'pipe'
        rows = []
        for (org, slot, project), dep in self.deployments.items():
            if (org, project) != (org_id, app_id):
                continue
            audience = audience_fields(slot)
            rows.append(
                {
                    'kind': 'pipe',
                    'audience': audience,
                    'version': dep['version'],
                    'state': dep['state'],
                    'artifactState': self.states.get((org, project, dep['version']), 'ready'),
                    'billingTeamId': dep.get('billingTeamId', ''),
                }
            )
        public = self.publics.get((org_id, app_id))
        if public:
            rows.append({'kind': 'pipe', 'audience': {'type': 'public', 'id': ''}, 'billingTeamId': '', **public})
        return rows

    async def deployments_artifact(self, org_id, project_id, version):
        return copy.deepcopy(self.artifacts[(org_id, project_id, version)])

    async def get_org_of_developer_id(self, developer_id):
        return self.developer_orgs.get(developer_id)

    async def get_developer_id(self, org_id):
        return next((dev for dev, org in self.developer_orgs.items() if org == org_id), None)


@pytest.fixture
def deployments(monkeypatch, serving):
    """The in-memory deployment surface behind ``ai.account.account``."""
    import ai.account

    fake = _Deployments()
    monkeypatch.setattr(ai.account, 'account', fake)
    return fake


def _caller(
    user_id='user-a', *, dev_team='team-1', teams=('team-1',), org='org-1', developer_id='acme', endpoints=None
):
    """An account with task permissions on each of ``teams``, each named its id capitalized (``Staging``)."""
    perms = ['task.control', 'task.data', 'task.monitor']
    return AccountInfo(
        auth='rr_key',
        userId=user_id,
        devTeam=dev_team,
        teamOrder=[dev_team],
        organization={
            'id': org,
            'name': '',
            'permissions': [],
            'teams': [{'id': team, 'name': team.capitalize(), 'permissions': perms} for team in teams],
            'developerId': developer_id,
        },
        endpoints=endpoints,
    )


@pytest.mark.asyncio
async def test_play_creates_the_sent_control_and_a_name_call_attaches_to_it(catalog, engines, deployments):
    """The caller's sent run is their control on @me: a name finds it and starts nothing, whatever @me publishes."""
    ts = _server()
    deployments.deploy('=user/user-a', billing='team-1')
    played = await _start(ts, _pipeline(), user='user-a')

    resolved = await _resolve(ts, ADDRESS, _caller('user-a'), 'task.data')

    assert resolved is played and resolved.rung == 'me' and resolved.deployment is None
    assert list(ts._task_control) == [played.key]


@pytest.mark.asyncio
async def test_a_dead_sent_run_gives_way_to_me_started_from_the_artifact(catalog, engines, deployments):
    """Stop means gone: the name gets @me's publication, started from the artifact with trigger='submit'."""
    ts = _server()
    deployments.deploy('=user/user-a', billing='team-1')
    played = await _start(ts, _pipeline(), user='user-a')
    await ts.stop_task(played.key)

    control = await _resolve(ts, ADDRESS, _caller('user-a'), 'task.data')

    assert control is not played and control.rung == 'me' and control.index_key == f'me.user-a.user-a.{ADDRESS}'
    assert (control.run_kind, control.owner_kind, control.owner_id) == ('deploy', 'user', 'user-a')
    assert control.trigger == 'submit'
    assert control.deployment == DeploymentRef(org_id='org-1', team_id='=user/user-a', project_id='acme.docBrain')
    assert control.teamId == 'team-1' and control.engine_state == 'running'

    # The next name call attaches to it
    assert await _resolve(ts, ADDRESS, _caller('user-a'), 'task.data') is control


@pytest.mark.asyncio
async def test_without_a_personal_deployment_the_team_answers(catalog, engines, deployments):
    """@team: the deployment of the caller's team, owned by that team."""
    ts = _server()
    deployments.deploy('=team/team-1')

    control = await _resolve(ts, ADDRESS, _caller('user-a'), 'task.data')

    assert control.rung == 'team' and control.index_key == f'team.team-1.user-a.{ADDRESS}'
    assert (control.owner_kind, control.owner_id, control.caller_id) == ('team', 'team-1', 'user-a')
    assert control.deployment == DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='acme.docBrain')

    # A teammate gets a control of their own (plan 8.3: one control per caller)
    with pytest.raises(TaskError) as err:
        await _attach(ts, ADDRESS, _caller('user-b'), 'task.data')
    assert err.value.code == TaskError.NOT_REGISTERED
    other = await _resolve(ts, ADDRESS, _caller('user-b'), 'task.data')
    assert other is not control and other.index_key == f'team.team-1.user-b.{ADDRESS}'
    assert (other.owner_id, other.userId, other.teamId) == ('team-1', 'user-b', 'team-1')


@pytest.mark.asyncio
async def test_a_non_owner_falls_past_the_owners_play_to_the_publication(catalog, engines, deployments):
    """Nobody can name another user's control: user-b reaches the team publication, not user-a's sent run."""
    ts = _server()
    deployments.deploy('=team/team-1')
    played = await _start(ts, _pipeline(), user='user-a')

    control = await _resolve(ts, ADDRESS, _caller('user-b'), 'task.data')

    assert control is not played and control.rung == 'team'
    # Identical content: another control on the same shared engine
    assert control.task is played.task and played.task.shared


@pytest.mark.asyncio
async def test_a_public_control_is_the_callers_and_carries_the_publishers_deployment(catalog, engines, deployments):
    """@public across orgs: owned and billed by the caller, released by the publisher's deployment."""
    ts = _server()
    deployments.publish(org='org-1')
    stranger = _caller('user-z', dev_team='team-z', teams=('team-z',), org='org-2', developer_id='globex')

    control = await _resolve(ts, ADDRESS, stranger, 'task.data')

    assert control.rung == 'public' and control.index_key == f'public.user-z.{ADDRESS}'
    assert control.address == ADDRESS
    assert (control.owner_kind, control.owner_id, control.userId) == ('user', 'user-z', 'user-z')
    # The caller's org pays; the store bills no team (plan 8.3); the caller's home team is the environment's
    assert (control.orgId, control.teamId, control.env_team) == ('org-2', '', 'team-z')
    assert control.deployment == DeploymentRef(org_id='org-1', team_id='@public', project_id='acme.docBrain')
    assert control.trigger == 'submit'
    assert await _attach(ts, ADDRESS, stranger, 'task.data') is control

    # The publisher's kill switch releases it
    assert await ts.release_deployment_holds(control.deployment) == 1
    assert control.key not in ts._task_control


@pytest.mark.asyncio
async def test_public_needs_ready_and_an_enabled_binding(catalog, engines, deployments):
    """The pipe serving gate: a public publication serves only a ready deployment that is enabled."""
    ts = _server()
    stranger = _caller('user-z', dev_team='team-z', teams=('team-z',), org='org-2', developer_id='globex')
    for state, review in (('enabled', 'submit'), ('disabled', 'ready'), ('enabled', 'failed')):
        deployments.publish(state=state, review=review)
        with pytest.raises(TaskError) as err:
            await _resolve(ts, ADDRESS, stranger, 'task.data')
        assert err.value.code == TaskError.NOT_REGISTERED


@pytest.mark.asyncio
async def test_a_scoped_key_reaches_its_users_sent_run_on_me(catalog, engines, deployments):
    """A scoped (machine) key is no exemption: its name call reaches its user's sent run, which @me answers first."""
    ts = _server()
    deployments.deploy('=user/user-a', billing='team-1')
    played = await _start(ts, _pipeline(), user='user-a')
    scoped = _caller('user-a', endpoints=[ADDRESS])

    control = await _resolve(ts, ADDRESS, scoped, 'task.data')

    assert control is played and control.rung == 'me' and control.deployment is None

    # Outside its scope the key is refused before anything starts
    with pytest.raises(PermissionError):
        await _resolve(ts, 'acme.otherPipe.webhook_1', scoped, 'task.data')


@pytest.mark.asyncio
async def test_not_registered_lists_the_rungs_actually_tried(catalog, engines, deployments):
    """not_found names the rungs walked, the same ladder for a scoped key."""
    ts = _server()
    for account, rungs in (
        (_caller('user-a'), ['@me', '@team', '@org', '@public']),
        (_caller('user-a', endpoints=[ADDRESS]), ['@me', '@team', '@org', '@public']),
    ):
        with pytest.raises(TaskError) as err:
            await _resolve(ts, ADDRESS, account, 'task.data')
        assert err.value.code == TaskError.NOT_REGISTERED
        assert err.value.rungsTried == rungs
        with pytest.raises(TaskError) as err:
            await _attach(ts, ADDRESS, account, 'task.data')
        assert err.value.rungsTried == rungs


def _order(first, *, endpoints=None, teams=('staging', 'production')):
    """A member of Staging and Production whose team order starts with ``first``."""
    return _caller('user-a', dev_team=first, teams=teams, endpoints=endpoints)


def _two_environments(deployments):
    """Publish docBrain to Staging v5 and Production v4, and otherPipe to Production v4 only."""
    deployments.deploy('=team/staging', version=5, billing='staging', pipeline=_pipeline(instructions=['v5']))
    deployments.deploy('=team/production', version=4, billing='production', pipeline=_pipeline(instructions=['v4']))
    deployments.deploy(
        '=team/production',
        version=4,
        billing='production',
        project='otherPipe',
        pipeline=_pipeline(project_id='otherPipe'),
    )


@pytest.mark.asyncio
async def test_team_order_answers_from_the_first_team_holding_the_name(catalog, engines, deployments):
    """Staging first: Staging's v5 for a pipe on both, Production's v4 for a pipe only Production holds."""
    ts = _server()
    _two_environments(deployments)

    both = await _resolve(ts, ADDRESS, _order('staging'), 'task.data')
    only = await _resolve(ts, 'acme.otherPipe.webhook_1', _order('staging'), 'task.data')

    assert (both.rung, both.owner_id, both.version) == ('team', 'staging', 5)
    assert (only.rung, only.owner_id, only.version) == ('team', 'production', 4)
    assert both.deployment.team_id == '=team/staging'


@pytest.mark.asyncio
async def test_reordering_flips_the_next_call_and_a_team_root_names_one_team(catalog, engines, deployments):
    """A reorder answers from the new first team even with the old one live; a team root names one team."""
    ts = _server()
    _two_environments(deployments)
    staging = await _resolve(ts, ADDRESS, _order('staging'), 'task.data')

    production = await _resolve(ts, ADDRESS, _order('production'), 'task.data')
    assert (production.owner_id, production.version) == ('production', 4)

    # The live staging control answers its root, by name in any case or by
    # id; the order is back for the next bare call
    assert await _resolve(ts, f'@staging/{ADDRESS}', _order('production'), 'task.data') is staging
    assert await _resolve(ts, f'@STAGING/{ADDRESS}', _order('production'), 'task.data') is staging
    assert await _resolve(ts, f'=team/staging/{ADDRESS}', _order('production'), 'task.data') is staging
    assert await _attach(ts, ADDRESS, _order('production'), 'task.data') is production
    with pytest.raises(PermissionError, match='not a member'):
        await _resolve(ts, f'=team/elsewhere/{ADDRESS}', _order('production'), 'task.data')
    with pytest.raises(PermissionError, match='not a member'):
        await _resolve(ts, f'@Elsewhere/{ADDRESS}', _order('production'), 'task.data')


@pytest.mark.asyncio
async def test_a_key_frozen_to_production_ignores_its_owners_order(catalog, engines, deployments):
    """An endpoints-scoped key resolves @team through its frozen team only."""
    ts = _server()
    _two_environments(deployments)
    key = _order('staging', endpoints=[ADDRESS], teams=('production',))

    control = await _resolve(ts, ADDRESS, key, 'task.data')

    assert (control.owner_id, control.version) == ('production', 4)
    # The frozen team stands in for the home team: environment and ledger agree
    assert (control.env_team, control.teamId, control.userId) == ('production', 'production', 'user-a')

    # A scoped key not pinned to one team resolves no team at all
    unpinned = _order('staging', endpoints=['acme.otherPipe.webhook_1'])
    with pytest.raises(TaskError) as err:
        await _resolve(ts, 'acme.otherPipe.webhook_1', unpinned, 'task.data')
    assert err.value.code == TaskError.NOT_REGISTERED


@pytest.mark.asyncio
async def test_the_environment_is_the_callers_home_team_and_the_ledger_the_serving_rung(catalog, engines, deployments):
    """Plan 8.3: the environment's team is always the caller's home team; the ledger team is the serving rung's."""
    ts = _server()
    _two_environments(deployments)

    # Production first: it answers, and it is also the home team
    answered = await _resolve(ts, ADDRESS, _order('production', teams=('production', 'staging')), 'task.data')
    assert (answered.env_team, answered.teamId, answered.userId) == ('production', 'production', 'user-a')

    # A Staging-first member calling Production's publication by root: the
    # ledger row is Production's, the environment Staging's
    member = _caller('user-b', dev_team='staging', teams=('staging', 'production'))
    rooted = await _resolve(ts, f'@production/{ADDRESS}', member, 'task.data')
    assert (rooted.env_team, rooted.teamId, rooted.userId, rooted.orgId) == ('staging', 'production', 'user-b', 'org-1')
    assert rooted is not answered

    played = await _start(ts, _pipeline(), user='user-a', team='staging')
    assert (played.env_team, played.teamId) == ('staging', 'staging')

    # A caller from another org on the store: their org pays, no ledger team,
    # their home team's environment
    deployments.publish(org='org-1')
    stranger = _caller('user-z', dev_team='team-z', teams=('team-y', 'team-z'), org='org-2', developer_id='globex')
    public = await _resolve(ts, ADDRESS, stranger, 'task.data')
    assert (public.owner_kind, public.owner_id) == ('user', 'user-z')
    assert (public.env_team, public.teamId, public.orgId, public.userId) == ('team-z', '', 'org-2', 'user-z')


@pytest.mark.asyncio
async def test_a_two_segment_address_with_several_live_sources_needs_a_source(catalog, engines):
    """Two sent runs on @me: the source index finds both and the caller must name one.

    A sent pipeline is no publication, so no default source is read for it (each run's pipeline carries the
    source it was started on); the default rule of a publishing rung is in ``test_resolve_target``.
    """
    ts = _server()
    webhook = await _start(ts, _pipeline(), user='user-a')
    prompt = await _start(ts, _pipeline(), user='user-a', source='prompt_1')

    with pytest.raises(TaskError) as err:
        await _attach(ts, 'acme.docBrain', _caller('user-a'), 'task.data')
    assert err.value.code == TaskError.SOURCE_REQUIRED
    assert err.value.sources == ['prompt_1', 'webhook_1']

    await ts.stop_task(prompt.key)
    assert await _attach(ts, 'acme.docBrain', _caller('user-a'), 'task.data') is webhook
    assert ts._task_control.sources_of('acme', 'docBrain') == ['webhook_1']


@pytest.mark.asyncio
async def test_a_two_segment_name_starts_the_artifacts_default_source(catalog, engines, deployments):
    """With nothing live, a two-segment name starts the pinned artifact's default source."""
    ts = _server()
    deployments.deploy('=team/team-1')

    control = await _resolve(ts, 'acme.docBrain', _caller('user-a'), 'task.data')

    assert control.address == ADDRESS and control.rung == 'team'


async def test_a_resolve_touches_constant_entries_however_large_the_registry():
    """100,000 controls at other addresses: a resolve probes O(1) + two per team."""
    ts = _server()
    registry = ts._task_control
    for n in range(100_000):
        other = TaskControl(
            developer_id='acme', project_id=f'pipe{n}', source='webhook_1', userId=f'user-{n % 97}', teamId='team-1'
        )
        other.address = f'acme.pipe{n}.webhook_1'
        other.control_id = other.key = f'=control/{n:032x}'
        registry[other.key] = other
    mine = TaskControl(
        developer_id='acme',
        project_id='docBrain',
        source='webhook_1',
        userId='user-a',
        caller_id='user-a',
        teamId='team-1',
    )
    mine.address = ADDRESS
    mine.control_id = mine.key = '=control/' + 'a' * 32
    mine.task = MagicMock()
    mine.task.is_task_complete.return_value = False
    mine.task.dormant_reason = None
    registry[mine.key] = mine
    teams = tuple(f'team-{n}' for n in range(5))

    # A hit on @me: one name-index probe
    registry.probes = 0
    assert await _attach(ts, ADDRESS, _caller('user-a', teams=teams), 'task.data') is mine
    assert registry.probes == 1

    # A miss on every rung, twice (live, then registered). An attach also
    # probes the caller's own, each team's and the org's run with no caller
    # (plan 8.3 watchers): 2 for me + 2 per team + 2 for the org + public per walk
    registry.probes = 0
    with pytest.raises(TaskError):
        await _attach(ts, 'acme.nowhere.webhook_1', _caller('user-a', teams=teams), 'task.data')
    assert registry.probes == 2 * (1 + 1 + 2 * len(teams) + 2 + 1)

    # The forget path keeps the indexes exact
    del registry[mine.key]
    assert registry.lookup(mine.index_key) == [] and registry.sources_of('acme', 'docBrain') == []
    assert registry.for_owner('=user/user-a') == []


@pytest.fixture
def restarts(monkeypatch):
    """Automatic restarts without waiting: the backoffs are recorded and pass at once."""
    slept: List[float] = []
    real_sleep = asyncio.sleep

    async def sleep(seconds):
        slept.append(seconds)
        await real_sleep(0)

    fake_asyncio = SimpleNamespace(
        **{name: getattr(asyncio, name) for name in dir(asyncio) if not name.startswith('_')}
    )
    fake_asyncio.sleep = sleep
    monkeypatch.setattr(task_server, 'asyncio', fake_asyncio)
    warned = MagicMock()
    monkeypatch.setattr(task_server, 'warning', warned)
    return SimpleNamespace(slept=slept, warned=warned)


async def _settle(ts) -> None:
    """Let every pending automatic restart run."""
    while ts._restart_tasks:
        await asyncio.gather(*list(ts._restart_tasks))


@pytest.mark.asyncio
async def test_a_crashed_listener_restarts_with_backoff_up_to_the_hourly_cap(catalog, engines, clock, restarts):
    """A ttl-0 holder's engine restarts on its own after 5 s, 10 s, ... and stays stopped after 5 an hour."""
    ts = _server()
    listener = await _start(ts, _pipeline(), user='user-a', ttl=0)

    # Five crashes after running: five restarts, the backoff doubling
    for _ in range(5):
        crashed = listener.task
        await _crash(crashed)
        await _settle(ts)
        assert listener.task is not crashed and listener.engine_state == 'running'
        assert listener.task.engine_key == crashed.engine_key
    assert restarts.slept == [5.0, 10.0, 20.0, 40.0, 80.0]

    # The sixth in the same hour: dormant, listed stopped, logged
    await _crash(listener.task)
    await _settle(ts)
    assert listener.dormant and listener.engine_state == 'stopped'
    assert restarts.slept == [5.0, 10.0, 20.0, 40.0, 80.0]
    restarts.warned.assert_called_once()

    # An hour later the budget is back and the backoff starts over
    clock.advance(3601)
    assert ts._listener_restart_delay(listener.key) == 5.0


@pytest.mark.asyncio
async def test_same_shape_listeners_have_independent_restart_budgets(catalog, engines, clock, restarts):
    """One listener exhausting its hourly cap never blocks a same-shape listener; aging holds are not charged."""
    ts = _server()
    first = await _start(ts, _pipeline(project_id='proj-a'), user='user-a', ttl=0)
    for _ in range(5):
        await _crash(first.task)
        await _settle(ts)
    await _crash(first.task)
    await _settle(ts)
    assert first.dormant and first.engine_state == 'stopped'

    # A second listener on the same shape (same engine key) gets its own fresh 5 s restart
    second = await _start(ts, _pipeline(project_id='proj-b'), user='user-a', ttl=0)
    assert second.task.engine_key == first.task.engine_key
    await _crash(second.task)
    await _settle(ts)
    assert second.engine_state == 'running' and not second.dormant
    assert restarts.slept == [5.0, 10.0, 20.0, 40.0, 80.0, 5.0]

    # An aging holder sharing the engine is never charged a restart slot
    caller = await _start(ts, _pipeline(project_id='proj-r'), user='user-a', ttl=3600)
    assert caller.task is second.task
    await _crash(second.task)
    await _settle(ts)
    assert restarts.slept[-1] == 10.0 and caller.key not in ts._engine_restarts

    # Unregistering a listener drops its restart history
    await ts.stop_task(first.key)
    assert first.key not in ts._engine_restarts


@pytest.mark.asyncio
async def test_capped_listener_does_not_piggyback_on_shared_live_engine_restart(catalog, engines, clock, restarts):
    """A capped listener sharing a live engine stays dormant when an uncapped peer restarts it."""
    ts = _server()
    first = await _start(ts, _pipeline(project_id='proj-a'), user='user-a', ttl=0)
    for _ in range(5):
        await _crash(first.task)
        await _settle(ts)
    assert len(ts._engine_restarts[first.key]) == 5 and not first.dormant

    # Second listener joins the same live engine (first is 5/5, second is 0/5)
    second = await _start(ts, _pipeline(project_id='proj-b'), user='user-a', ttl=0)
    shared = first.task
    assert second.task is shared

    await _crash(shared)
    await _settle(ts)
    assert restarts.slept == [5.0, 10.0, 20.0, 40.0, 80.0, 5.0]
    assert second.task is not shared and second.engine_state == 'running' and not second.dormant
    assert first.task is shared and first.dormant and first.engine_state == 'stopped'


@pytest.mark.asyncio
@pytest.mark.parametrize('action', ['stop', 'age'])
async def test_capped_listener_does_not_restart_when_claiming_peer_leaves_during_backoff(
    catalog, engines, clock, restarts, action
):
    """If the only claiming peer stops or turns aging mid-backoff, capped and aging holders stay dormant."""
    ts = _server()
    first = await _start(ts, _pipeline(project_id='proj-a'), user='user-a', ttl=0)
    for _ in range(5):
        await _crash(first.task)
        await _settle(ts)
    second = await _start(ts, _pipeline(project_id='proj-b'), user='user-a', ttl=0)
    caller = await _start(ts, _pipeline(project_id='proj-r'), user='user-a', ttl=3600)
    shared = first.task
    assert second.task is shared and caller.task is shared

    entered = asyncio.Event()
    release = asyncio.Event()

    async def gated_sleep(seconds):
        restarts.slept.append(seconds)
        entered.set()
        await release.wait()

    task_server.asyncio.sleep = gated_sleep
    await _crash(shared)
    await entered.wait()
    if action == 'stop':
        await ts.stop_task(second.key)
    else:
        second.ttl = 3600
        shared.acquire(second.key, 3600, second.ages_engine)
    assert not shared.ages
    release.set()
    await _settle(ts)

    assert first.task is shared and first.dormant and first.engine_state == 'stopped'
    assert caller.task is shared and caller.dormant
    if action == 'age':
        assert second.task is shared and second.dormant


@pytest.mark.asyncio
async def test_a_listener_restart_cap_notifies_owner_status_output_run_log_and_ops(catalog, engines, clock, restarts):
    """When the hourly listener restart cap is hit, owner status, output events, run log, and OPS all report it."""
    ts = _server()
    task_events: List[tuple] = []
    server_events: List[tuple] = []

    async def capture_task_event(event_type, key, event, *args, **kwargs):
        task_events.append((event_type, key, event))

    async def capture_server_event(event_type, event, *args, **kwargs):
        server_events.append((event_type, event))

    ts.broadcast_task_event = capture_task_event
    ts.broadcast_server_event = capture_server_event

    # A private engine: the owner's status and output notices are a private engine's (#4551 shares by default)
    listener = await _start(ts, _pipeline(), user='user-a', ttl=0, args=['--isolated'])

    # First 5 crashes schedule automatic restarts; status stays 'Stopped unexpectedly' and output notes the delay
    pending_status = None
    for idx in range(5):
        crashed = listener.task
        crashed._crash = 'SIGKILL (code 9)'
        await _crash(crashed)
        if idx == 0:
            pending_status = (crashed.get_status().status, crashed.get_status().exitMessage)
        await _settle(ts)
    assert pending_status == ('Stopped unexpectedly', 'Stopped unexpectedly')
    assert any(
        ev.get('event') == 'output' and 'automatic restart' in (ev.get('body') or {}).get('output', '').lower()
        for _, _, ev in task_events
    )

    # Attach a mock run-log writer before the 6th (capped) crash so we verify both output append and run-end detail
    task_events.clear()
    server_events.clear()
    capped_engine = listener.task
    capped_engine._crash = 'SIGKILL (code 9)'
    appended: List[dict] = []
    writer = SimpleNamespace(
        is_live=True,
        is_opening=False,
        last_offered_seq=0,
        mark_ending=MagicMock(),
        append=appended.append,
        end_run=AsyncMock(return_value=True),
    )
    capped_engine._run_logs[listener.key] = writer

    await _crash(capped_engine)
    await _settle(ts)

    # Status and exitMessage distinguish capped stop from a crash awaiting restart
    capped_status = (capped_engine.get_status().status, capped_engine.get_status().exitMessage)
    assert capped_status != pending_status
    assert 'leaving it stopped' in capped_status[0].lower()
    assert 'automatic restarts' in capped_status[1].lower()

    # Live owner output event and run log both record the give-up
    outputs = [(ev.get('body') or {}).get('output', '') for _, _, ev in task_events if ev.get('event') == 'output']
    assert any('leaving it stopped' in line.lower() for line in outputs)
    assert any(
        'leaving it stopped' in ((ev.get('body') or {}).get('output', '')).lower()
        for ev in appended
        if ev.get('event') == 'output'
    )
    writer.end_run.assert_awaited_once()
    assert 'leaving it stopped' in writer.end_run.await_args.args[1].lower()

    # OPS stream receives listener_restart_stopped
    ops = [ev for ev_type, ev in server_events if ev_type == EVENT_TYPE.OPS and ev.get('event') == 'apaevt_ops']
    assert any(
        (ev.get('body') or {}).get('kind') == 'listener_restart_stopped'
        and 'leaving it stopped' in ((ev.get('body') or {}).get('message', '')).lower()
        for ev in ops
    )


@pytest.mark.asyncio
async def test_a_shared_listener_restart_and_cap_reach_every_holder(catalog, engines, clock, restarts):
    """On a shared engine each holder gets the restart and cap notices: an output line of its own and its status."""
    ts = _server()
    task_events: List[tuple] = []

    async def capture_task_event(event_type, key, event, *args, **kwargs):
        task_events.append((event_type, key, event))

    async def capture_server_event(event_type, event, *args, **kwargs):
        pass

    ts.broadcast_task_event = capture_task_event
    ts.broadcast_server_event = capture_server_event

    # Two users' listeners on the default (shared) engine
    a = await _start(ts, _pipeline(), user='user-a', team='team-a', org='org-a', ttl=0)
    b = await _start(ts, _pipeline(), user='user-b', team='team-b', org='org-b', ttl=0)
    assert a.task is b.task and a.task.shared

    def outputs(key):
        return [
            (ev.get('body') or {}).get('output', '').lower()
            for _, to, ev in task_events
            if to == key and ev.get('event') == 'output'
        ]

    # The first backoff waits until the test lets it pass, so the holders' view meanwhile can be read
    gate = asyncio.Event()

    async def held_sleep(seconds):
        restarts.slept.append(seconds)
        await gate.wait()

    task_server.asyncio.sleep = held_sleep

    # A crash schedules the automatic restart: each holder hears of it, and reads it in its status meanwhile
    crashed = a.task
    await _crash(crashed)
    assert a.task is crashed and a.dormant
    for holder in (a, b):
        assert any('automatic restart scheduled in 5s' in line for line in outputs(holder.key))
        view = holder.status_view()
        assert 'automatic restart scheduled in 5s' in view['status'].lower()
        assert view['exitMessage'] == ''
    gate.set()
    await _settle(ts)
    assert a.task is not crashed and a.task is b.task and a.engine_state == 'running'
    # The restarted engine has no notice: its holders' status is the shared engine's blank again
    assert a.status_view()['status'] == ''

    # Four more crashes, then the sixth in the hour: the cap
    for _ in range(4):
        await _crash(a.task)
        await _settle(ts)
    task_events.clear()
    capped = a.task
    await _crash(capped)
    await _settle(ts)
    assert a.dormant and b.dormant and a.task is capped
    for holder in (a, b):
        assert any('leaving it stopped' in line for line in outputs(holder.key))
        view = holder.status_view()
        assert view['engine']['availability'] == 'stopped'
        assert 'leaving it stopped' in view['status'].lower()
        assert 'leaving it stopped' in view['exitMessage'].lower()


@pytest.mark.asyncio
async def test_a_listener_restart_failure_cap_and_mid_restart_stop(catalog, engines, clock, restarts, monkeypatch):
    """Failed restart attempts retry up to the cap and notify owner + OPS; stopping mid-restart emits nothing."""
    ts = _server()
    task_events: List[tuple] = []
    server_events: List[tuple] = []

    async def capture_task_event(event_type, key, event, *args, **kwargs):
        task_events.append((event_type, key, event))

    async def capture_server_event(event_type, event, *args, **kwargs):
        server_events.append((event_type, event))

    ts.broadcast_task_event = capture_task_event
    ts.broadcast_server_event = capture_server_event

    # Case 1: listener crashes once, then every ensure_engine attempt raises until the hourly cap is reached
    listener = await _start(ts, _pipeline(), user='user-a', ttl=0, args=['--isolated'])
    monkeypatch.setattr(ts, 'ensure_engine', AsyncMock(side_effect=RuntimeError('boom')))
    listener.task._crash = 'SIGKILL (code 9)'
    await _crash(listener.task)
    await _settle(ts)

    assert restarts.slept == [5.0, 10.0, 20.0, 40.0, 80.0]
    view = listener.status_view()
    assert 'leaving it stopped' in view['status'].lower()
    assert any(
        ev.get('event') == 'output' and 'automatic restart failed' in (ev.get('body') or {}).get('output', '').lower()
        for _, _, ev in task_events
    )
    ops_kinds = [
        (ev.get('body') or {}).get('kind')
        for ev_type, ev in server_events
        if ev_type == EVENT_TYPE.OPS and ev.get('event') == 'apaevt_ops'
    ]
    assert 'listener_restart_stopped' in ops_kinds
    assert 'output' not in ops_kinds

    # Case 2: listener is stopped while ensure_engine is in flight -> no extra retry slot, no OPS leak
    task_events.clear()
    server_events.clear()
    restarts.slept.clear()
    ts2 = _server()
    ts2.broadcast_task_event = capture_task_event
    ts2.broadcast_server_event = capture_server_event
    listener2 = await _start(ts2, _pipeline(), user='user-a', ttl=0, args=['--isolated'])

    async def stop_during_restart(control):
        await ts2.stop_task(control.key)
        raise RuntimeError('stopped mid-restart')

    monkeypatch.setattr(ts2, 'ensure_engine', stop_during_restart)
    listener2.task._crash = 'SIGKILL (code 9)'
    await _crash(listener2.task)
    await _settle(ts2)

    assert restarts.slept == [5.0]
    assert not any(ev_type == EVENT_TYPE.OPS for ev_type, _ in server_events)


@pytest.mark.asyncio
async def test_a_stopping_server_restarts_no_crashed_listener(catalog, engines, restarts):
    """Once the stop begins no listener restarts behind its seal: the crash leaves the holders dormant."""
    ts = _server()
    listener = await _start(ts, _pipeline(), user='user-a', ttl=0)

    ts.stop_listener_restarts()
    await _crash(listener.task)
    await _settle(ts)

    assert listener.dormant and listener.engine_state == 'stopped'
    assert restarts.slept == [] and not ts._restart_tasks


@pytest.mark.asyncio
async def test_uvicorn_exiting_blocks_listener_restart_before_lifespan_shutdown(catalog, engines, restarts):
    """R08-C05-06-b1: once uvicorn sets should_exit on SIGTERM/stop, no crashed listener restarts during drain."""
    ts = _server()
    uv = SimpleNamespace(should_exit=False, force_exit=False)
    ts._server.server = uv
    listener = await _start(ts, _pipeline(), user='user-a', ttl=0)
    # Set after the start: a stopping server refuses new starts (#4939)
    uv.should_exit = True

    await _crash(listener.task)
    await _settle(ts)

    assert listener.dormant and listener.engine_state == 'stopped'
    assert restarts.slept == [] and not ts._restart_tasks


@pytest.mark.asyncio
async def test_uvicorn_exiting_aborts_already_scheduled_listener_restart(catalog, engines, monkeypatch):
    """R08-C05-06-b1: a listener restart already sleeping in backoff aborts if uvicorn begins exiting."""
    ts = _server()
    uv = SimpleNamespace(should_exit=False, force_exit=False)
    ts._server.server = uv
    listener = await _start(ts, _pipeline(), user='user-a', ttl=0)
    crashed = listener.task

    async def flip_exit_during_backoff(delay):
        uv.should_exit = True

    monkeypatch.setattr(task_server.asyncio, 'sleep', flip_exit_during_backoff)

    await _crash(crashed)
    await _settle(ts)

    assert listener.task is crashed and listener.dormant and listener.engine_state == 'stopped'


@pytest.mark.asyncio
async def test_ensure_engine_refuses_new_build_if_shutdown_begins_while_waiting_in_start_gate(
    catalog, engines, restarts, monkeypatch
):
    """#4987417846: if server shutdown begins while a listener restart waits in the start lock, _build refuses."""
    ts = _server()
    uv = SimpleNamespace(should_exit=False, force_exit=False)
    ts._server.server = uv
    listener = await _start(ts, _pipeline(), user='user-a', ttl=0)
    crashed = listener.task
    key = crashed.engine_key
    built_before = len(engines)

    entered_gate = asyncio.Event()
    orig_try_start_lock = ts._engines.try_start_lock

    async def spy_try_start_lock(lock_key):
        if lock_key == key and ts._restart_tasks:
            entered_gate.set()
        return await orig_try_start_lock(lock_key)

    monkeypatch.setattr(ts._engines, 'try_start_lock', spy_try_start_lock)

    # Hold the start lock before the crash so _restart_listener blocks inside ensure_engine's start gate.
    async with ts._engines.start_lock(key):
        await _crash(crashed)
        await asyncio.wait_for(entered_gate.wait(), timeout=2.0)
        assert listener.dormant
        assert ts._restart_tasks
        uv.should_exit = True

    await _settle(ts)
    assert len(engines) == built_before
    assert listener.task is crashed and listener.dormant and listener.engine_state == 'stopped'


@pytest.mark.asyncio
async def test_a_crashed_request_response_engine_waits_for_a_request(catalog, engines, restarts):
    """No ttl-0 holder: the crash leaves the holders dormant and nothing restarts on its own."""
    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=3600)

    await _crash(control.task)
    await _settle(ts)

    assert control.dormant and restarts.slept == []
    assert ts._engine_restarts == {}


@pytest.mark.asyncio
async def test_a_request_that_restarts_a_dormant_engine_during_a_restart_keeps_its_hold(
    catalog, engines, clock, monkeypatch
):
    """A request on the dormant control during the restart's checks moves its hold; the restart keeps that hold."""
    ts = _server()
    dev = await _start(ts, _pipeline(), user='user-a', ttl=3600)
    stopped = dev.task
    await _idle_out(ts, clock)
    assert dev.dormant
    resolve = task_server.resolve_credentials
    moved = {}

    async def during_setup(control, told=None):
        """Resolve the credentials, a request restarting the dormant engine first."""
        # An id-based request reaches the dormant control while its restart
        # is checked: ensure_engine starts the key again and the control's
        # hold moves onto the replacement engine
        if not moved:
            moved['engine'] = await ts.ensure_engine(dev)
            assert dev.task is moved['engine'] and moved['engine'] is not stopped
        return await resolve(control, told)

    monkeypatch.setattr(task_server, 'resolve_credentials', during_setup)
    conn = MagicMock()
    conn._account_info = _account('user-a')
    result = await ts.restart_task({'arguments': {'token': dev.control_id, 'pipeline': _pipeline()}}, conn=conn)

    # The same control, on the replacement its request started; the stale
    # stopped engine holds nothing of it, so its terminate is the last hold
    replacement = moved['engine']
    assert result['token'] == dev.control_id and dev.task is replacement
    assert replacement.holds == {dev.key} and stopped.holds == frozenset()
    await ts.stop_task(dev.key)
    assert (replacement, 'user') in engines


# =============================================================================
# A DORMANT CONTROL'S RESTART ASKS THE PRE-LAUNCH REFUSAL AGAIN
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize('hosted', [True, False])
async def test_a_dormant_controls_restart_asks_the_pre_launch_refusal_again(
    catalog, engines, clock, deployments, monkeypatch, hosted
):
    """Item 9: ensure_engine refuses, in Step 7's words, a dormant control whose spec holds the engine's $ENV[...]
    macro, before it starts an engine or takes a hold, on every engine, self-hosted included.

    The spec is changed by hand, standing for a control admitted before the rule: ensure_engine reads the spec
    as written and the rules (hosted or not, the engine's environment, the node definitions) as they are when
    the engine starts again.
    """
    ts = _server()
    control = await _start(ts, _pipeline(instructions=['Be brief.']), user='user-a', ttl=3600)
    stopped = control.task
    await _idle_out(ts, clock)
    assert control.dormant

    prompt = next(component for component in control.pipeline['components'] if component['id'] == 'prompt_1')
    prompt.setdefault('config', {})['instructions'] = ['$ENV[ROCKETRIDE_OPENAI_KEY]']
    monkeypatch.setattr(task_engine, '_is_saas_engine', lambda: hosted)

    with pytest.raises(ValueError, match=r'prompt_1: config\.instructions\[0\] holds \$ENV\[\.\.\.\]'):
        await ts.ensure_engine(control)
    assert control.dormant and control.task is stopped


@pytest.mark.asyncio
async def test_two_versions_of_a_published_node_run_on_two_engines(catalog, engines, monkeypatch):
    """Each control's spec resolves its callers' version of a published node: one version shares, two do not."""
    versions = iter(['sha-1', 'sha-2', 'sha-1'])

    async def resolve_kinds(account_info, pipeline, *, strict=True, engine_rows=True):
        # A start's resolution (the published nodes, then the seeded ones); a lookup's reads none here
        if not engine_rows:
            return {}, {}
        return {'acme.echo': {'sha256': next(versions), 'module': 'acme__echo'}}, {}

    async def requirement_files(node):
        # The rail's files of a version, which the stand-in rows above have no store path for
        return {'requirements.txt': f'echo-of-{node["sha256"]}\n'}

    monkeypatch.setattr(task_server.node_store, 'resolve_kinds', resolve_kinds)
    monkeypatch.setattr(task_server.node_store, 'requirement_files', requirement_files)
    # A server started with no node sources: every node's files are its rail version's
    monkeypatch.setattr(rocketlib, 'nodesSourceDir', lambda: '', raising=False)
    ts = _server()
    a = await _publish(ts, _pipeline(), user='user-a', org='org-a')
    b = await _publish(ts, _pipeline(), user='user-b', org='org-b')
    c = await _publish(ts, _pipeline(), user='user-c', org='org-c')

    assert a.task is not b.task and a.task is c.task
    assert a.nodes['acme.echo']['sha256'] == 'sha-1' and b.nodes['acme.echo']['sha256'] == 'sha-2'
    # The engine unpacks the version its key names
    assert a.task.nodes == a.nodes and b.task.nodes == b.nodes
    # And its task file carries that version's requirement files, by the node's folder
    assert a.node_requirements == {'acme__echo': {'requirements.txt': 'echo-of-sha-1\n'}}
    assert b.node_requirements == {'acme__echo': {'requirements.txt': 'echo-of-sha-2\n'}}
    assert a.task.node_requirements == a.node_requirements and b.task.node_requirements == b.node_requirements
    # The files are no part of the engine key: the third control, served the first version, shares its engine
    assert c.node_requirements == a.node_requirements


@pytest.mark.asyncio
async def test_two_versions_of_a_seeded_platform_node_run_on_two_engines(catalog, engines, monkeypatch):
    """Two versions of a seeded platform node (platform_nodes) get distinct engine keys and engines."""
    versions = iter(['plat-sha-1', 'plat-sha-2', 'plat-sha-1'])

    async def resolve_kinds(account_info, pipeline, *, strict=True, engine_rows=True):
        if not engine_rows:
            return {}, {}
        return {}, {'rocketride.prompt': {'sha256': next(versions), 'module': 'prompt'}}

    async def requirement_files(node):
        return {}

    monkeypatch.setattr(task_server.node_store, 'resolve_kinds', resolve_kinds)
    monkeypatch.setattr(task_server.node_store, 'requirement_files', requirement_files)
    monkeypatch.setattr(rocketlib, 'nodesSourceDir', lambda: '', raising=False)
    ts = _server()
    a = await _publish(ts, _pipeline(), user='user-a', org='org-a')
    b = await _publish(ts, _pipeline(), user='user-b', org='org-b')
    c = await _publish(ts, _pipeline(), user='user-c', org='org-c')

    assert a.spec_engine_key != b.spec_engine_key
    assert a.spec_engine_key == c.spec_engine_key
    assert a.task is not b.task and a.task is c.task
    assert a.platform_nodes['rocketride.prompt']['sha256'] == 'plat-sha-1'
    assert b.platform_nodes['rocketride.prompt']['sha256'] == 'plat-sha-2'


@pytest.mark.asyncio
async def test_a_source_promoted_to_a_listener_after_the_calls_own_read_is_refused_on_the_spec_as_built(
    catalog, engines, deployments, monkeypatch
):
    """The call reads its source's kind before the run's nodes are resolved: the kind the spec is built with decides."""
    monkeypatch.setitem(DEFAULTS, 'rocketride.telegram_src', {'mode': 'Source'})
    monkeypatch.setitem(PATHS, 'rocketride.telegram_src', 'nodes.telegram_src')
    monkeypatch.setitem(CLASSES, 'rocketride.telegram_src', ['source'])
    monkeypatch.setitem(KINDS, 'rocketride.telegram_src', 'listener')
    # The call's own read answered from the node version served before the promotion: a request source
    monkeypatch.setattr(TaskServer, '_drives_itself', staticmethod(lambda components, source, nodes=None: False))
    ts = _server()
    listener = {
        'schema': 2,
        'project_id': 'docBrain',
        'name': 'Doc brain',
        'source': 'src_1',
        'components': [
            {'id': 'src_1', 'provider': 'rocketride.telegram_src', 'config': {}},
            {
                'id': 'prompt_1',
                'provider': 'rocketride.prompt',
                'config': {},
                'input': [{'lane': 'questions', 'from': 'src_1'}],
            },
        ],
    }
    deployments.deploy('=team/team-1', pipeline=listener)
    data_only = AccountInfo(
        auth='rr_key',
        userId='user-a',
        devTeam='team-1',
        teamOrder=['team-1'],
        organization={
            'id': 'org-1',
            'name': '',
            'permissions': [],
            'teams': [{'id': 'team-1', 'name': 'Team-1', 'permissions': ['task.data']}],
            'developerId': 'acme',
        },
    )

    with pytest.raises(PermissionError, match="Permission 'task.control' denied for this task"):
        await _resolve(ts, 'acme.docBrain', data_only, 'task.data')

    assert list(ts._task_control) == [] and ts._engines == {}


@pytest.mark.asyncio
async def test_releasing_one_holder_of_shared_engine_ends_only_its_run_log(catalog, engines):
    """Releasing one holder of a live engine closes only its own run-log chapter and respects shared continua."""
    ts = _server()
    first = await _start(ts, _pipeline(project_id='proj-a'), user='user-a')
    second = await _start(ts, _pipeline(project_id='proj-b'), user='user-a')
    third = await _start(ts, _pipeline(project_id='proj-c'), user='user-a')
    engine = first.task
    assert second.task is engine and third.task is engine and engine.is_live

    writer_a = MagicMock(key='=user/user-a/proj-a.webhook_1.dev')
    writer_a.end_run = AsyncMock(return_value=True)
    writer_b = MagicMock(key='=user/user-a/proj-b.webhook_1.dev')
    writer_b.end_run = AsyncMock(return_value=True)
    writer_c = MagicMock(key='=user/user-a/proj-c.webhook_1.dev')
    writer_c.end_run = AsyncMock(return_value=True)
    engine._run_logs[first.key] = writer_a
    engine._run_logs[second.key] = writer_b
    engine._run_logs[third.key] = writer_c

    # User terminate closes second's chapter with cancelled/user and empty exit text (engine did not exit)
    engine.shared = True
    await ts.release_hold(engine, second, 'user')

    assert second.key not in engine._run_logs
    writer_b.mark_ending.assert_called_once()
    writer_b.end_run.assert_awaited_once_with('cancelled', '', reason='user')
    writer_a.end_run.assert_not_awaited()
    assert await engine._run_log_for(second.key) is None

    # TTL expiry closes third's chapter with ok/ttl
    await ts.release_hold(engine, third, 'ttl')
    writer_c.end_run.assert_awaited_once_with('ok', '', reason='ttl')

    # Another holder on the same continuum (even without a _run_logs entry yet) keeps the shared writer open.
    # One caller has one control per pipe, so the holder is another pipe whose stream the writer stands for
    same_continuum = await _start(ts, _pipeline(project_id='proj-d'), user='user-a')
    assert same_continuum.task is engine and same_continuum.key not in engine._run_logs
    writer_a.key = engine._continuum_key_for(same_continuum.key)
    await ts.release_hold(engine, first, 'user')

    assert first.key not in engine._run_logs
    assert engine._run_logs.get(same_continuum.key) is writer_a
    writer_a.end_run.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancelling_end_control_run_log_does_not_abandon_writer(catalog, engines):
    """Cancelling end_control_run_log while waiting on writer.end_run() still completes the writer close."""
    ts = _server()
    first = await _start(ts, _pipeline(project_id='proj-a'), user='user-a')
    second = await _start(ts, _pipeline(project_id='proj-b'), user='user-a')
    engine = first.task
    assert second.task is engine and engine.is_live

    started = asyncio.Event()
    allow_finish = asyncio.Event()
    finished = asyncio.Event()

    async def slow_end_run(outcome, exit_text, *, reason=None):
        started.set()
        await allow_finish.wait()
        finished.set()
        return True

    writer_b = MagicMock(key='=user/user-a/proj-b.webhook_1.dev')
    writer_b.end_run = AsyncMock(side_effect=slow_end_run)
    engine._run_logs[second.key] = writer_b

    engine.shared = True
    release_task = asyncio.create_task(ts.release_hold(engine, second, 'user'))
    await asyncio.wait_for(started.wait(), timeout=5)

    release_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await release_task

    assert second.key not in engine._run_logs
    assert len(engine._ending_run_logs) == 1
    allow_finish.set()
    await asyncio.wait_for(finished.wait(), timeout=5)
    await asyncio.sleep(0)
    assert len(engine._ending_run_logs) == 0


@pytest.mark.asyncio
async def test_cancelling_end_control_run_log_while_waiting_for_lock_still_closes_writer(catalog, engines):
    """Cancelling release_hold while end_control_run_log awaits _run_log_open_lock still closes the writer."""
    ts = _server()
    first = await _start(ts, _pipeline(project_id='proj-a'), user='user-a')
    second = await _start(ts, _pipeline(project_id='proj-b'), user='user-a')
    engine = first.task
    assert second.task is engine and engine.is_live

    finished = asyncio.Event()

    async def mark_finished(outcome, exit_text, *, reason=None):
        finished.set()
        return True

    writer_b = MagicMock(key='=user/user-a/proj-b.webhook_1.dev')
    writer_b.end_run = AsyncMock(side_effect=mark_finished)
    engine._run_logs[second.key] = writer_b
    engine.shared = True

    async with engine._run_log_open_lock:
        release_task = asyncio.create_task(ts.release_hold(engine, second, 'user'))
        await asyncio.sleep(0)
        assert len(engine._ending_run_logs) == 1

        release_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await release_task

    await asyncio.wait_for(finished.wait(), timeout=5)
    await asyncio.sleep(0)
    assert second.key not in engine._run_logs
    writer_b.end_run.assert_awaited_once_with('cancelled', '', reason='user')
    assert len(engine._ending_run_logs) == 0


@pytest.mark.asyncio
async def test_overlapping_upload_attachments_do_not_terminate_until_last_releases(catalog, engines):
    """Creator releasing while another overlapping upload holds an attachment keeps the control alive until both release."""
    ts = _server()
    conn1 = MagicMock()
    conn1.get_connection_id.return_value = 101
    conn2 = MagicMock()
    conn2.get_connection_id.return_value = 102
    pipeline = _pipeline(project_id='upload-shared')

    r1 = await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': pipeline}},
        conn=conn1,
        client_id='user-a',
        user_id='user-a',
        team_id='team-a',
        org_id='org-a',
        developer_id='acme',
    )
    r2 = await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': pipeline}},
        conn=conn2,
        client_id='user-a',
        user_id='user-a',
        team_id='team-a',
        org_id='org-a',
        developer_id='acme',
    )
    assert r1['converged'] == 'started' and r2['converged'] == 'none' and r1['token'] == r2['token']
    control = ts.control_by_key(r1['token'])

    # Creator finishes first: borrower is still attached, so control stays running
    assert await ts.release_task_attachment(control, 101, created=True) is False
    assert r1['token'] in ts._task_control and control.task.is_live

    # Borrower finishes second: no attachments or open pipes remain, so control stops cleanly
    assert await ts.release_task_attachment(control, 102, created=False) is True
    assert r1['token'] not in ts._task_control


@pytest.mark.asyncio
async def test_upload_release_leaves_persistent_start_control_running(catalog, engines):
    """A control started by a connection that disconnected without releasing stays alive after an upload releases."""
    ts = _server()
    start_conn = MagicMock()
    start_conn.get_connection_id.return_value = 201
    start_conn._authenticated = True
    start_conn._account_info = SimpleNamespace(userId='user-a')
    start_conn._client_info = {}
    upload_conn = MagicMock()
    upload_conn.get_connection_id.return_value = 202
    pipeline = _pipeline(project_id='upload-persistent')

    r_start = await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': pipeline}},
        conn=start_conn,
        client_id='user-a',
        user_id='user-a',
        team_id='team-a',
        org_id='org-a',
        developer_id='acme',
    )
    await ts._dapbase_on_disconnected(start_conn)

    r_upload = await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': pipeline}},
        conn=upload_conn,
        client_id='user-a',
        user_id='user-a',
        team_id='team-a',
        org_id='org-a',
        developer_id='acme',
    )
    assert r_upload['converged'] == 'none' and r_upload['token'] == r_start['token']
    control = ts.control_by_key(r_start['token'])

    assert await ts.release_task_attachment(control, 202, created=False) is False
    assert r_start['token'] in ts._task_control and control.task.is_live


@pytest.mark.asyncio
async def test_upload_release_does_not_stop_control_while_open_pipe_is_active(catalog, engines):
    """A creator releasing while an open pipe is active leaves the control running."""
    ts = _server()
    conn = MagicMock()
    conn.get_connection_id.return_value = 301
    pipeline = _pipeline(project_id='upload-open-pipe')

    res = await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': pipeline}},
        conn=conn,
        client_id='user-a',
        user_id='user-a',
        team_id='team-a',
        org_id='org-a',
        developer_id='acme',
    )
    control = ts.control_by_key(res['token'])
    control.open_pipes[1] = [MagicMock()]

    assert await ts.release_task_attachment(control, 301, created=True) is False
    assert res['token'] in ts._task_control and control.task.is_live

    # When the last open pipe closes and settle_drains runs, the deferred release stops the control automatically.
    control.open_pipes.clear()
    await ts.settle_drains(control)
    assert res['token'] not in ts._task_control


@pytest.mark.asyncio
async def test_release_task_attachment_returns_stop_task_false_when_teardown_is_pending(catalog, engines, monkeypatch):
    """#4993915550: release_task_attachment returns False when stop_task returns False (pending teardown)."""
    ts = _server()
    conn = MagicMock()
    conn.get_connection_id.return_value = 401
    pipeline = _pipeline(project_id='upload-slow-stop')

    res = await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': pipeline}},
        conn=conn,
        client_id='user-a',
        user_id='user-a',
        team_id='team-a',
        org_id='org-a',
        developer_id='acme',
    )
    control = ts.control_by_key(res['token'])
    monkeypatch.setattr(ts, 'stop_task', AsyncMock(return_value=False))

    assert await ts.release_task_attachment(control, 401, created=True) is False


@pytest.mark.asyncio
async def test_use_skips_control_being_terminated_or_removed(catalog, engines, monkeypatch):
    """A use() racing terminate() or remove_task() never hands back the dying control (R04-C04-05-b1)."""
    ts = _server()
    first = await _start(ts, _pipeline(), user='user-a')
    entered = asyncio.Event()
    release = asyncio.Event()
    orig_announce = ts._announce_ended

    async def slow_announce(control, reason):
        entered.set()
        await release.wait()
        return await orig_announce(control, reason)

    monkeypatch.setattr(ts, '_announce_ended', slow_announce)
    removing = asyncio.create_task(ts.remove_task(first.key, reason='user'))
    await entered.wait()

    # While first is paused inside remove_task's _announce_ended, a new use() must not reuse it
    second = await _start(ts, _pipeline(), user='user-a')
    assert second is not first and second.control_id != first.control_id

    release.set()
    await removing
    assert first.key not in ts._task_control and ts._task_control[second.key] is second
    assert second.task.holds == {second.key}


@pytest.mark.asyncio
async def test_use_skips_control_terminated_during_wait_for_running_without_leaking_ignored(
    catalog, engines, monkeypatch
):
    """A control terminated while use(wait_for_running=True, useExisting=True) awaits is never handed back.

    The call is refused with TASK_STOPPED (the request rules of #4551: a stop that began while the caller's
    control came up is not answered with), and the next use() starts a fresh control with nothing ignored.
    """
    ts = _server()
    first = await _start(ts, _pipeline(), user='user-a')
    orig_wait = first.task.wait_for_running

    async def terminate_mid_wait(*, start=False):
        if first.key in ts._task_control:
            await ts.stop_task(first.key)
        return await orig_wait(start=start)

    monkeypatch.setattr(first.task, 'wait_for_running', terminate_mid_wait)
    req = {'command': 'execute', 'arguments': {'pipeline': _pipeline(instructions=['updated']), 'useExisting': True}}

    async def use() -> Dict[str, Any]:
        return await ts.start_task(
            req,
            MagicMock(),
            client_id='user-a',
            user_id='user-a',
            team_id='team-1',
            org_id='org-1',
            developer_id='acme',
            wait_for_running=True,
        )

    with pytest.raises(TaskError) as refused:
        await use()
    assert refused.value.code == TaskError.STOPPED

    result = await use()
    assert result['reused'] is False and result['token'] != first.control_id
    assert result['ignored'] == []


@pytest.mark.asyncio
async def test_use_refuses_control_removed_while_wait_for_running_ends_normally(catalog, engines, monkeypatch):
    """A control removed while its engine came up is refused after the wait, not handed back as reused.

    The wait itself ends normally here, and ``remove_task`` has finished (``stopping`` is back to 0), so
    neither ``wait_for_running`` nor ``_refuse_stopping`` refuses: only the registry check after
    ``_bring_up`` in ``_reuse`` (R04-C04-05-b1) does.
    """
    ts = _server()
    first = await _start(ts, _pipeline(), user='user-a')
    removed = []

    async def remove_mid_wait(*, start=False):
        removed.append(await ts.remove_task(first.key))
        return None

    monkeypatch.setattr(first.task, 'wait_for_running', remove_mid_wait)
    req = {'command': 'execute', 'arguments': {'pipeline': _pipeline(), 'useExisting': True}}
    answers = []

    with pytest.raises(TaskError) as refused:
        answers.append(
            await ts.start_task(
                req,
                MagicMock(),
                client_id='user-a',
                user_id='user-a',
                team_id='team-1',
                org_id='org-1',
                developer_id='acme',
                wait_for_running=True,
            )
        )
    assert removed == [first] and not first.stopping
    assert isinstance(refused.value, PermissionError) and refused.value.code == TaskError.PERMISSION_DENIED
    assert answers == [] and first.key not in ts._task_control


@pytest.mark.asyncio
async def test_ttl_does_not_release_control_while_open_pipe_is_within_reap_timeout(catalog, engines, clock):
    """An open pipe holds a short-ttl control alive between writes up to CONST_DATA_PIPE_TIMEOUT (R04-C04-08-b1)."""
    from ai.modules.task.commands.cmd_data import DataCommands

    ts = _server()
    control = await _start(ts, _pipeline(), user='user-a', ttl=10)
    control.task._send_data = AsyncMock(
        side_effect=[
            {'body': {'pipeId': 1, 'traceId': '1.1.1'}},
            {'body': {'ok': True}},
            {'body': {'text': ['done']}},
        ]
    )
    conn = DataCommands.__new__(DataCommands)
    conn._server = ts
    conn._account_info = _account('user-a')
    conn._connection_id = 1
    conn._session_epoch = 0
    conn._transport = None
    conn.get_control = lambda req, perm='': ts.control_by_id(
        (req.get('arguments') or {}).get('token') or '', conn._account_info, perm or None
    )
    conn._require_credit = AsyncMock()
    conn.debug_message = MagicMock()
    conn.build_response = lambda req, body=None: {'body': body}

    await DataCommands.on_rrext_process(
        conn, {'command': 'rrext_process', 'arguments': {'token': control.control_id, 'subcommand': 'open'}}
    )
    # Pause 50s (> ttl=10, < CONST_DATA_PIPE_TIMEOUT=60): still alive
    clock.advance(50)
    await ts._ttl_cycle()
    assert control.key in ts._task_control and control.task.is_live and not control.stopping

    # Write refreshes OpenPipe.last_activity, so surviving past the original 60s mark works
    await DataCommands.on_rrext_process(
        conn,
        {
            'command': 'rrext_process',
            'arguments': {
                'token': control.control_id,
                'subcommand': 'write',
                'pipeId': 1,
                'traceId': '1.1.1',
                'data': b'x',
            },
        },
    )
    clock.advance(55)  # t=105 (55s after write < 60s reap timeout)
    await ts._ttl_cycle()
    assert control.key in ts._task_control and control.task.is_live and not control.stopping

    # Past CONST_DATA_PIPE_TIMEOUT (t=110 = 60s after write), abandoned pipe no longer holds the control
    clock.advance(5)
    await ts._ttl_cycle()
    await asyncio.gather(*list(ts._ttl_stops))
    # A ttl stop ends the control and its last hold's engine; the cleanup pass removes the ended control (#4551)
    assert not control.task.is_live


@pytest.mark.asyncio
async def test_callers_attaching_to_a_timed_out_start_get_engine_start_failed(catalog, engines, monkeypatch):
    """Both attach paths (existing control and twin reuse) wrap wait_for_running TimeoutError as ENGINE_START_FAILED."""
    ts = _server()
    in_start = asyncio.Event()
    finish_start = asyncio.Event()
    wait_calls = 0
    all_waiting = asyncio.Event()
    release_wait = asyncio.Event()
    gate_entries = 0

    real_acquire = ts._acquire_engine

    async def counting_acquire(*args, **kwargs):
        nonlocal gate_entries
        gate_entries += 1
        return await real_acquire(*args, **kwargs)

    async def slow_start(self):
        self.state = EngineState.STARTING
        in_start.set()
        await finish_start.wait()

    async def timed_out_wait(self, *, start=False):
        nonlocal wait_calls
        wait_calls += 1
        if wait_calls >= 4:
            all_waiting.set()
        await release_wait.wait()
        raise TimeoutError('No subprocess events received')

    monkeypatch.setattr(ts, '_acquire_engine', counting_acquire)
    monkeypatch.setattr(TaskEngine, 'start_task', slow_start)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', timed_out_wait)

    def _call(pipeline):
        return ts.start_task(
            {'command': 'execute', 'arguments': {'pipeline': copy.deepcopy(pipeline)}},
            MagicMock(),
            client_id='user-a',
            user_id='user-a',
            team_id='team-1',
            org_id='org-1',
            developer_id='acme',
            wait_for_running=True,
        )

    async def _until(ready) -> None:
        async def spin():
            while not ready():
                await asyncio.sleep(0)

        await asyncio.wait_for(spin(), timeout=5)

    # t0 holds the engine start_lock in slow_start so t1 (same shape, different project from t0) queues on the
    # gate, and t2 (t1's pipe) waits on t1's admission (#4551), then answers on t1's control once it registered.
    t0 = asyncio.create_task(_call(_copy()))
    await asyncio.wait_for(in_start.wait(), timeout=5)
    t1 = asyncio.create_task(_call(_pipeline()))
    t2 = asyncio.create_task(_call(_pipeline()))
    await _until(lambda: gate_entries >= 2)
    finish_start.set()
    # Wait for t0, t1, t2 to reach wait_for_running (t1's control is now registered), then t3 finds t1's control
    await _until(lambda: wait_calls >= 3)
    t3 = asyncio.create_task(_call(_pipeline()))
    await asyncio.wait_for(all_waiting.wait(), timeout=5)
    assert gate_entries == 2  # t0 and t1 entered the gate; t2 and t3 attached to t1's control (_bring_up)
    release_wait.set()

    results = await asyncio.gather(t0, t1, t2, t3, return_exceptions=True)
    for err in results:
        assert isinstance(err, TaskError), f'expected TaskError, got {type(err).__name__}: {err}'
        assert err.code == TaskError.ENGINE_START_FAILED
        assert err.engineKey
        assert err.address
