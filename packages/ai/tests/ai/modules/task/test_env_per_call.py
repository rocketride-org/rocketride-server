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

"""Environment per call (plan 6.2, 0 S5): the spec keeps its placeholders, each control resolves its own values.

The engine key and task file are env-independent; a private engine carries
its owner's referenced values as its default env; a control's values come
from ITS team context and ride ``_caller.env`` on every frame, and expand the
control's config on the open (``_caller.config``); a placeholder is legal
only in a config value and only for a ``ROCKETRIDE_*`` name. A request from
anyone but the run's own person carries that caller's own values instead.
"""

from __future__ import annotations

from typing import Any, Dict, List
from unittest.mock import AsyncMock

import pytest

from ai.modules.task import caller_stamp
from ai.modules.task.launcher.base import LaunchLine
from ai.modules.task.pipeline import validate_placeholders
from ai.modules.task.task_control import DeploymentRef, typed_caller_config
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.task_server_facade import _InProcessConn
from ai.modules.task.types import TaskError

from . import test_task_engine_sharing as sharing
from .test_task_engine_sharing import ADDRESS, _caller, _pipeline, _server, _start

catalog = sharing.catalog
engines = sharing.engines
deployments = sharing.deployments
serving = sharing.serving

# =============================================================================
# PLACEHOLDER VALIDATION
# =============================================================================


def test_a_placeholder_in_a_config_value_naming_a_rocketride_variable_is_legal():
    pipeline = _pipeline(instructions=['${ROCKETRIDE_TONE}'])
    assert validate_placeholders(pipeline) == []


@pytest.mark.parametrize(
    ('mutate', 'where'),
    [
        # A placeholder id is reported under the id as written
        (lambda p: p['components'][1].update(id='${ROCKETRIDE_ID}'), '${ROCKETRIDE_ID}'),
        (lambda p: p['components'][1].update(provider='${ROCKETRIDE_PROVIDER}'), 'prompt_1'),
        (
            lambda p: p['components'][1]['input'].__setitem__(0, {'lane': 'questions', 'from': '${ROCKETRIDE_FROM}'}),
            'prompt_1',
        ),
        (lambda p: p.update(source='${ROCKETRIDE_SOURCE}'), 'pipeline'),
    ],
)
def test_a_placeholder_outside_a_config_value_is_an_error(mutate, where):
    """Ids, providers, connections and the source cannot vary per caller: they are what the pipeline IS."""
    pipeline = _pipeline()
    mutate(pipeline)
    errors = validate_placeholders(pipeline)
    assert [e['id'] for e in errors] == [where]
    assert 'only allowed in a component config value' in errors[0]['message']


def test_a_placeholder_outside_the_rocketride_prefix_is_an_error():
    """${HOME} in a config value would reach into the server's own environment (plan 0 S5)."""
    errors = validate_placeholders(_pipeline(instructions=['${HOME}']))
    assert errors == [{'id': 'prompt_1', 'message': 'placeholder ${HOME} must name a ROCKETRIDE_* variable'}]


@pytest.mark.asyncio
async def test_start_refuses_a_pipeline_with_a_placeholder_outside_a_config_value(catalog, engines):
    """A provider that varies per caller is refused at start (a placeholder id fails the address grammar first)."""
    ts = _server()
    pipeline = _pipeline()
    pipeline['components'][1]['provider'] = '${ROCKETRIDE_PROVIDER}'
    with pytest.raises(TaskError) as err:
        await _start(ts, pipeline)
    assert err.value.code == TaskError.INVALID_ARGUMENT and err.value.field == 'pipeline'


# =============================================================================
# THE CONTROL'S ENVIRONMENT
# =============================================================================


@pytest.mark.asyncio
async def test_a_controls_env_is_its_referenced_values_from_its_environment_chain(
    catalog, engines, deployments, monkeypatch
):
    """Only the names the spec references, resolved with the caller's home team as the team layer."""
    asked = []

    async def merged(user_id, org_id, team_id):
        asked.append((user_id, org_id, team_id))
        return {'ROCKETRIDE_TONE': 'dry', 'ROCKETRIDE_OTHER': 'never sent'}

    monkeypatch.setattr(deployments, 'get_merged_env', merged)
    ts = _server()
    control = await _start(ts, _pipeline(instructions=['${ROCKETRIDE_TONE}']))

    assert control.env == {'ROCKETRIDE_TONE': 'dry'}
    assert asked == [('user-a', 'org-1', 'team-1')]
    assert control.env_team == 'team-1'


@pytest.mark.asyncio
async def test_a_spec_without_placeholders_asks_the_account_nothing(catalog, engines, deployments, monkeypatch):
    asked = AsyncMock(return_value={'ROCKETRIDE_TONE': 'dry'})
    monkeypatch.setattr(deployments, 'get_merged_env', asked)
    ts = _server()
    control = await _start(ts, _pipeline())

    assert control.env == {}
    asked.assert_not_awaited()


@pytest.mark.asyncio
async def test_two_controls_on_one_engine_carry_their_own_values(catalog, engines, deployments, monkeypatch):
    """One owner, one shape, two team contexts: one engine, each control's env is its own and expands ITS config."""

    async def merged(user_id, org_id, team_id):
        return {'ROCKETRIDE_TONE': f'tone-of-{team_id}'}

    monkeypatch.setattr(deployments, 'get_merged_env', merged)
    ts = _server()
    a = await _start(ts, _pipeline(instructions=['${ROCKETRIDE_TONE}']), user='user-a', team='team-1')
    b = await _start(
        ts, _pipeline(project_id='other', instructions=['${ROCKETRIDE_TONE}']), user='user-a', team='team-2'
    )

    assert a.task is b.task
    assert (a.env, b.env) == ({'ROCKETRIDE_TONE': 'tone-of-team-1'}, {'ROCKETRIDE_TONE': 'tone-of-team-2'})
    # The identity keeps the placeholder; the open carries each control's expansion (plan 5.3)
    prompt = a.index_map.to_index('prompt_1')
    assert a.config_hash == b.config_hash and a.config[prompt]['instructions'] == ['${ROCKETRIDE_TONE}']
    stamps = [caller_stamp.mint(sharing._caller(), c, correlation_id='r', subcommand='open') for c in (a, b)]
    assert [s['config'][prompt]['instructions'] for s in stamps] == [['tone-of-team-1'], ['tone-of-team-2']]
    assert all(s['controlId'] == c.control_id for s, c in zip(stamps, (a, b)))
    assert 'config' not in caller_stamp.mint(sharing._caller(), a, correlation_id='r', subcommand='write')


@pytest.mark.asyncio
async def test_an_account_that_cannot_answer_leaves_the_control_without_env(catalog, engines, deployments, monkeypatch):
    monkeypatch.setattr(deployments, 'get_merged_env', AsyncMock(side_effect=RuntimeError('ledger down')))
    ts = _server()
    control = await _start(ts, _pipeline(instructions=['${ROCKETRIDE_TONE}']))
    assert control.env == {}


# =============================================================================
# TYPED PLACEHOLDERS: A WHOLE-PLACEHOLDER LEAF TAKES ITS DECLARED TYPE
# =============================================================================


def _typed_pipeline(**leaves):
    """The webhook -> prompt pipeline with ``leaves`` set on the prompt's config."""
    pipeline = _pipeline()
    pipeline['components'][1]['config'].update(leaves)
    return pipeline


async def _open_config(ts, pipeline, env, account, monkeypatch):
    """Start a control whose ``account`` answers ``env``; the prompt's config as its open carries it (at its stack index)."""
    monkeypatch.setattr(account, 'get_merged_env', AsyncMock(return_value=env))
    control = await _start(ts, pipeline)
    stamp = caller_stamp.mint(sharing._caller(), control, correlation_id='r', subcommand='open')
    return control, stamp['config'][control.index_map.to_index('prompt_1')]


@pytest.mark.asyncio
async def test_an_integer_leaf_set_to_a_placeholder_reaches_the_engine_as_an_int(
    catalog, engines, deployments, monkeypatch
):
    """${ROCKETRIDE_EDGE} on an integer leaf: the stored value keeps the placeholder, the open carries 1024."""
    ts = _server()
    control, config = await _open_config(
        ts, _typed_pipeline(maxTokens='${ROCKETRIDE_EDGE}'), {'ROCKETRIDE_EDGE': '1024'}, deployments, monkeypatch
    )
    assert config['maxTokens'] == 1024 and isinstance(config['maxTokens'], int)
    assert control.config[control.index_map.to_index('prompt_1')]['maxTokens'] == '${ROCKETRIDE_EDGE}'


@pytest.mark.asyncio
async def test_a_boolean_leaf_set_to_a_placeholder_reaches_the_engine_as_a_bool(
    catalog, engines, deployments, monkeypatch
):
    ts = _server()
    _, config = await _open_config(
        ts, _typed_pipeline(stream='${ROCKETRIDE_STREAM}'), {'ROCKETRIDE_STREAM': 'true'}, deployments, monkeypatch
    )
    assert config['stream'] is True


@pytest.mark.asyncio
async def test_a_placeholder_inside_a_longer_string_stays_a_string(catalog, engines, deployments, monkeypatch):
    """Only a leaf that IS one placeholder is typed; text around it is text, whatever the env value looks like."""
    ts = _server()
    _, config = await _open_config(
        ts,
        _typed_pipeline(label='edge ${ROCKETRIDE_EDGE}', instructions=['Tone: ${ROCKETRIDE_EDGE}']),
        {'ROCKETRIDE_EDGE': '1024'},
        deployments,
        monkeypatch,
    )
    assert config['label'] == 'edge 1024' and config['instructions'] == ['Tone: 1024']


@pytest.mark.asyncio
async def test_an_unfilled_placeholder_on_a_typed_leaf_is_left_to_the_engine(
    catalog, engines, deployments, monkeypatch
):
    """No env value: the placeholder rides as written (the engine's resolver passes a placeholder untyped)."""
    ts = _server()
    _, config = await _open_config(ts, _typed_pipeline(maxTokens='${ROCKETRIDE_EDGE}'), {}, deployments, monkeypatch)
    assert config['maxTokens'] == '${ROCKETRIDE_EDGE}'


@pytest.mark.asyncio
async def test_a_value_that_does_not_fit_its_typed_leaf_is_refused_at_the_door(
    catalog, engines, deployments, monkeypatch
):
    """A non-numeric env value on an integer leaf is invalid_argument naming the leaf; nothing starts."""
    monkeypatch.setattr(deployments, 'get_merged_env', AsyncMock(return_value={'ROCKETRIDE_EDGE': 'lots'}))
    ts = _server()
    with pytest.raises(TaskError) as err:
        await _start(ts, _typed_pipeline(maxTokens='${ROCKETRIDE_EDGE}'))
    assert (err.value.code, err.value.field) == (TaskError.INVALID_ARGUMENT, 'maxTokens')
    assert '"maxTokens" expects integer (from ${ROCKETRIDE_EDGE})' in str(err.value)
    assert 'lots' not in str(err.value), 'the env value never leaves with the refusal'
    assert ts._task_control == {} and ts._engines == {}


class _DottedView:
    """One integer leaf under a branch block whose name carries a dot."""

    def __iter__(self):
        return iter(['maxTokens'])

    def path_of(self, key):
        return 'models.gpt-5.2.maxTokens'

    def descriptor_of(self, key):
        return {'type': 'integer'}


def test_a_typed_leaf_under_a_dotted_branch_name_takes_its_type():
    """``models.gpt-5.2.maxTokens``: the walk matches stored keys against the path, never the path split at its dots."""
    stored = {'models': {'gpt-5.2': {'maxTokens': '${ROCKETRIDE_EDGE}'}}}
    expanded = {'models': {'gpt-5.2': {'maxTokens': '1024'}}}
    assert typed_caller_config(stored, expanded, _DottedView()) == {'models': {'gpt-5.2': {'maxTokens': 1024}}}


def test_a_placeholder_followed_by_a_newline_is_not_one_whole_placeholder():
    """Only the placeholder itself is typed: anything after it, a newline included, keeps the expansion a string."""
    stored = {'models': {'gpt-5.2': {'maxTokens': '${ROCKETRIDE_EDGE}\n'}}}
    expanded = {'models': {'gpt-5.2': {'maxTokens': '1024\n'}}}
    assert typed_caller_config(stored, expanded, _DottedView())['models']['gpt-5.2']['maxTokens'] == '1024\n'


# =============================================================================
# THE ENGINE'S DEFAULT ENV AND THE TASK FILE
# =============================================================================


@pytest.mark.asyncio
async def test_a_private_engines_default_env_is_its_owners_referenced_values():
    """The engine's view of the spec for the checks is expanded; what runs keeps the placeholders."""
    from ai.modules.task.task_engine import TaskEngine
    from unittest.mock import MagicMock

    engine = TaskEngine(
        server=MagicMock(),
        id='t',
        project_id='p',
        source='s',
        engine_key='hash:user-a',
        address='acme.p.s',
        pipeline={},
        shared=False,
        env_source=AsyncMock(return_value={'ROCKETRIDE_TONE': 'dry', 'ROCKETRIDE_OTHER': 'x'}),
    )
    spec = {
        'schema': 2,
        'components': [{'id': 'c', 'provider': 'prompt', 'config': {'instructions': '${ROCKETRIDE_TONE}'}}],
    }

    assert await engine._default_env(spec) == {'ROCKETRIDE_TONE': 'dry'}
    assert (await engine._resolve_pipeline(spec))['components'][0]['config']['instructions'] == 'dry'
    line = LaunchLine()
    task = engine._build_task(spec, {'ROCKETRIDE_TONE': 'dry'}, line=line)
    # The task file is the SHAPE (C.22): no config at all; the default env
    # rides the launch line, never the file (R293)
    assert task['config']['pipeline']['components'][0] == {'id': 'c', 'provider': 'prompt', 'config': {}}
    assert task['config']['env'] == {} and task['launchLine'] == 1
    assert line.env == {'ROCKETRIDE_TONE': 'dry'}


@pytest.mark.asyncio
async def test_a_shared_engine_has_no_default_env():
    from ai.modules.task.task_engine import TaskEngine
    from unittest.mock import MagicMock

    source = AsyncMock(return_value={'ROCKETRIDE_TONE': 'dry'})
    engine = TaskEngine(
        server=MagicMock(),
        id='t',
        project_id='p',
        source='s',
        engine_key='hash',
        address='acme.p.s',
        pipeline={},
        shared=True,
        env_source=source,
    )
    spec = {
        'schema': 2,
        'components': [{'id': 'c', 'provider': 'prompt', 'config': {'instructions': '${ROCKETRIDE_TONE}'}}],
    }

    assert await engine._default_env(spec) == {}
    source.assert_not_awaited()
    line = LaunchLine()
    task = engine._build_task(spec, {}, line=line)
    assert task['config']['env'] == {} and line.env == {}


# =============================================================================
# EACH CALLER'S REQUEST CARRIES ITS CALLER'S VALUES
# =============================================================================

#: A user whose chain defines none of the names the pipeline references.
UNDEFINED = 'user-none'


@pytest.fixture
def chains(deployments, monkeypatch):
    """
    Every chain answers by the ids it is asked for: ``ROCKETRIDE_K`` reads ``user/org/team``.

    The account answers names the pipeline does not reference too, as the
    hosted provider does; ``UNDEFINED``'s chain has no ``ROCKETRIDE_K``.
    Returns the ``(user, org, team)`` of every ask, in order.
    """
    asked: List[tuple] = []

    async def merged(user_id, org_id, team_id):
        asked.append((user_id, org_id, team_id))
        values = {'ROCKETRIDE_OTHER': 'never sent'}
        if user_id != UNDEFINED:
            values['ROCKETRIDE_K'] = f'{user_id}/{org_id}/{team_id}'
        return values

    monkeypatch.setattr(deployments, 'get_merged_env', merged)
    return asked


@pytest.fixture
def frames(chains, monkeypatch):
    """The engine's data path, in memory: every frame's arguments, in order."""
    sent: List[Dict[str, Any]] = []

    async def send(self, request):
        arguments = request['arguments']
        sent.append(arguments)
        if arguments['subcommand'] == 'open':
            return {'body': {'pipeId': 1, 'traceId': 'n.e.1'}}
        if arguments['subcommand'] == 'close':
            return {'body': {'objects': 1}}
        return {'body': {}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    return sent


def _person(user_id, home, *teams, org='org-1'):
    """``user_id`` acting in ``org``, home team ``home``, with task permissions on ``home`` and ``teams``."""
    return _caller(user_id, dev_team=home, teams=(home, *teams), org=org)


def _org_admin(user_id='user-admin'):
    """An org admin of org-1 who is in team-1 with no stored team permissions of their own."""
    account = _person(user_id, 'team-a', 'team-1')
    account.organization['permissions'] = ['org.admin']
    for team in account.organization['teams']:
        team['permissions'] = []
    return account


def _sys_admin(*teams):
    """sys.admin acting in org-1, home team the first of ``teams`` (none when empty)."""
    account = _caller('user-sys', dev_team='', teams=())
    account.organization['teams'] = [{'id': team, 'name': team, 'permissions': []} for team in teams]
    account.sysPermissions = ['sys.admin']
    return account


def _conn(ts, account) -> _InProcessConn:
    """A connection of ``account`` on ``ts``: its control ids go through ``control_by_id``."""
    conn = _InProcessConn(ts)
    conn._account_info = account
    conn._authenticated = True
    return conn


async def _open(ts, account, control, sent) -> Dict[str, Any]:
    """``account`` opens a pipe on ``control`` by its id; the ``_caller`` the engine received."""
    conn = _conn(ts, account)
    await conn.on_rrext_process(
        conn.build_request('rrext_process', arguments={'subcommand': 'open', 'token': control.control_id})
    )
    return sent[-1]['_caller']


async def _team_run(ts, deployments, person):
    """``person``'s control of team-1's publication, which references ``${ROCKETRIDE_K}``."""
    deployments.deploy('=team/team-1', pipeline=_pipeline(instructions=['${ROCKETRIDE_K}']))
    return await sharing._resolve(ts, ADDRESS, person, 'task.data')


def _instructions(control, stamp):
    """The prompt's instructions as the stamp's config carries them."""
    return stamp['config'][control.index_map.to_index('prompt_1')]['instructions']


@pytest.mark.asyncio
async def test_a_teammate_calling_a_persons_team_run_by_id_gets_their_own_value(catalog, engines, deployments, frames):
    """Y holds task.data on team-1 and opens X's control of its publication: Y's chain, never X's."""
    ts = _server()
    control = await _team_run(ts, deployments, _person('user-x', 'team-x', 'team-1'))
    assert control.env == {'ROCKETRIDE_K': 'user-x/org-1/team-x'}

    stamp = await _open(ts, _person('user-y', 'team-y', 'team-1'), control, frames)

    assert stamp['env'] == {'ROCKETRIDE_K': 'user-y/org-1/team-y'}
    assert _instructions(control, stamp) == ['user-y/org-1/team-y']


@pytest.mark.asyncio
async def test_the_runs_person_stamps_the_controls_own_key_and_another_caller_a_key_of_their_values(
    catalog, engines, deployments, frames, chains
):
    """The engine keys an IGlobal by what built it: the run's person stamps the control's key byte for byte; a
    teammate stamps the fingerprint of the configuration resolved with their own values, which changes with them.
    """
    from ai.modules.task.task_control import global_key_of

    ts = _server()
    person = _person('user-x', 'team-x', 'team-1')
    control = await _team_run(ts, deployments, person)

    own = await _open(ts, person, control, frames)
    teammate = await _open(ts, _person('user-y', 'team-y', 'team-1'), control, frames)

    assert own['globalKey'] == control.global_key
    expected = global_key_of(control.resolved_caller_config({'ROCKETRIDE_K': 'user-y/org-1/team-y'}))
    assert teammate['globalKey'] == expected != control.global_key
    # The same values again: the same fingerprint (one slot); their values changed: another one
    again = await _open(ts, _person('user-y', 'team-y', 'team-1'), control, frames)
    assert again['globalKey'] == teammate['globalKey']
    moved = await _open(ts, _person('user-y', 'team-z', 'team-1'), control, frames)
    assert moved['env'] == {'ROCKETRIDE_K': 'user-y/org-1/team-z'}
    assert moved['globalKey'] not in (teammate['globalKey'], control.global_key)


@pytest.mark.asyncio
async def test_a_callers_fingerprint_follows_a_restart_the_owners_key_cannot_tell_apart(
    catalog, engines, deployments, frames, monkeypatch
):
    """The owner's K and Z are equal, a caller's are not: swapping the two placeholders keeps the owner's key but
    must give the caller a new fingerprint (their IGlobal is built from another configuration now).
    """
    from .test_restart_in_place import _restart

    async def merged(user_id, org_id, team_id):
        if user_id == 'user-sys':
            return {'ROCKETRIDE_K': 'k-sys', 'ROCKETRIDE_Z': 'z-sys'}
        return {'ROCKETRIDE_K': 'same', 'ROCKETRIDE_Z': 'same'}

    monkeypatch.setattr(deployments, 'get_merged_env', merged)
    ts = _server()
    control = await _start(
        ts, _pipeline(instructions=['${ROCKETRIDE_K}', '${ROCKETRIDE_Z}']), user='user-x', team='team-x'
    )
    owner_key = control.global_key
    before = await _open(ts, _sys_admin('team-s'), control, frames)

    await _restart(ts, control, _pipeline(instructions=['${ROCKETRIDE_Z}', '${ROCKETRIDE_K}']), user='user-x')
    after = await _open(ts, _sys_admin('team-s'), control, frames)

    assert control.global_key == owner_key, 'the owner resolves both configurations alike'
    assert _instructions(control, after) == ['z-sys', 'k-sys']
    assert after['globalKey'] != before['globalKey']


def test_a_callers_fingerprint_is_the_controls_own_for_none_or_its_own_values():
    """``global_key_for``: None and the control's own values are the control's key, unchanged."""
    from ai.modules.task.task_control import TaskControl

    control = TaskControl.__new__(TaskControl)
    control.global_key = 'k' * 64
    control.env = {'ROCKETRIDE_K': 'mine'}
    control._caller_keys = {}

    assert control.global_key_for(None) == 'k' * 64
    assert control.global_key_for({'ROCKETRIDE_K': 'mine'}) == 'k' * 64


@pytest.mark.asyncio
async def test_an_org_admin_calling_a_persons_team_run_gets_their_own_value(catalog, engines, deployments, frames):
    """An org admin reaches every team's runs; the values are still the admin's own."""
    ts = _server()
    control = await _team_run(ts, deployments, _person('user-x', 'team-x', 'team-1'))

    stamp = await _open(ts, _org_admin(), control, frames)

    assert stamp['env'] == {'ROCKETRIDE_K': 'user-admin/org-1/team-a'}
    assert _instructions(control, stamp) == ['user-admin/org-1/team-a']


@pytest.mark.asyncio
async def test_sys_admin_calling_a_persons_own_run_gets_their_own_value(catalog, engines, deployments, frames):
    """sys.admin reaches X's @spec run; X's personal value stays X's."""
    ts = _server()
    control = await _start(ts, _pipeline(instructions=['${ROCKETRIDE_K}']), user='user-x', team='team-x')
    assert control.env == {'ROCKETRIDE_K': 'user-x/org-1/team-x'}

    stamp = await _open(ts, _sys_admin('team-s'), control, frames)

    assert stamp['env'] == {'ROCKETRIDE_K': 'user-sys/org-1/team-s'}
    assert _instructions(control, stamp) == ['user-sys/org-1/team-s']


@pytest.mark.asyncio
async def test_a_submit_to_another_persons_control_by_id_carries_the_callers_own_values(
    catalog, engines, deployments, frames
):
    """submit(name='=control/<id>') by a teammate: every frame of the round trip carries the teammate's values."""
    ts = _server()
    control = await _team_run(ts, deployments, _person('user-x', 'team-x', 'team-1'))
    conn = _conn(ts, _person('user-y', 'team-y', 'team-1'))

    await conn.on_rrext_submit(conn.build_request('rrext_submit', arguments={'name': control.control_id, 'data': 'q'}))

    assert [f['subcommand'] for f in frames] == ['open', 'write', 'close']
    assert all(f['_caller']['env'] == {'ROCKETRIDE_K': 'user-y/org-1/team-y'} for f in frames)
    assert _instructions(control, frames[0]['_caller']) == ['user-y/org-1/team-y']


@pytest.mark.asyncio
async def test_the_person_acting_in_another_org_gets_that_orgs_chain(catalog, engines, deployments, frames):
    """The same user in another org is another caller: their chain there, not the run's."""
    ts = _server()
    control = await _start(ts, _pipeline(instructions=['${ROCKETRIDE_K}']), user='user-x', team='team-x')

    stamp = await _open(ts, _person('user-x', 'team-z', org='org-2'), control, frames)

    assert stamp['env'] == {'ROCKETRIDE_K': 'user-x/org-2/team-z'}
    assert _instructions(control, stamp) == ['user-x/org-2/team-z']


@pytest.mark.asyncio
async def test_the_later_frames_of_another_callers_pipe_keep_that_callers_values(catalog, engines, deployments, frames):
    """Y's write and close name Y's pipe: they carry the values Y's open resolved, not the run's."""
    ts = _server()
    control = await _team_run(ts, deployments, _person('user-x', 'team-x', 'team-1'))
    teammate = _person('user-y', 'team-y', 'team-1')
    await _open(ts, teammate, control, frames)

    for arguments in (
        {'subcommand': 'write', 'pipeId': 1, 'traceId': 'n.e.1', 'data': b'q', 'token': control.control_id},
        {'subcommand': 'close', 'pipeId': 1, 'traceId': 'n.e.1', 'token': control.control_id},
    ):
        conn = _conn(ts, teammate)
        await conn.on_rrext_process(conn.build_request('rrext_process', arguments=arguments))

    assert [f['subcommand'] for f in frames] == ['open', 'write', 'close']
    assert all(f['_caller']['env'] == {'ROCKETRIDE_K': 'user-y/org-1/team-y'} for f in frames)


@pytest.mark.asyncio
async def test_a_name_the_callers_chain_does_not_define_is_absent_for_them(catalog, engines, deployments, frames):
    """As at a start of their own: the name is left out and its placeholder stays unfilled."""
    ts = _server()
    pipeline = _pipeline(instructions=['${ROCKETRIDE_K}'])
    control = await _team_run(ts, deployments, _person('user-x', 'team-x', 'team-1'))
    own = await _start(ts, pipeline, user=UNDEFINED, team='team-n')

    stamp = await _open(ts, _person(UNDEFINED, 'team-n', 'team-1'), control, frames)

    assert stamp['env'] == own.env == {}
    assert _instructions(control, stamp) == ['${ROCKETRIDE_K}']


@pytest.mark.asyncio
async def test_the_person_keeps_the_runs_values(catalog, engines, deployments, frames, chains):
    """X's own request carries the values the run's start resolved; nothing is asked again."""
    ts = _server()
    person = _person('user-x', 'team-x', 'team-1')
    control = await _team_run(ts, deployments, person)
    asked = len(chains)

    stamp = await _open(ts, person, control, frames)

    assert stamp['env'] == control.env == {'ROCKETRIDE_K': 'user-x/org-1/team-x'}
    assert _instructions(control, stamp) == ['user-x/org-1/team-x']
    assert len(chains) == asked


@pytest.mark.asyncio
async def test_an_unattended_run_keeps_its_values_for_every_caller(catalog, engines, deployments, frames):
    """A run with no person (a schedule, a run-now) carries the run's values whoever calls it."""
    ts = _server()
    deployment = DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='docBrain')
    control = await _start(
        ts,
        _pipeline(instructions=['${ROCKETRIDE_K}']),
        user='',
        run_kind='deploy',
        owner_kind='team',
        deployment=deployment,
    )
    assert control.caller_id == '' and control.env == {'ROCKETRIDE_K': '/org-1/team-1'}

    for account in (_person('user-y', 'team-y', 'team-1'), _org_admin()):
        stamp = await _open(ts, account, control, frames)
        assert stamp['env'] == {'ROCKETRIDE_K': '/org-1/team-1'}
        assert _instructions(control, stamp) == ['/org-1/team-1']


@pytest.mark.asyncio
async def test_another_callers_chain_is_asked_with_their_own_ids(catalog, engines, deployments, frames, chains):
    """The provider checks no membership: it is handed the caller's user, org and home team, or no team."""
    ts = _server()
    control = await _team_run(ts, deployments, _person('user-x', 'team-x', 'team-1'))

    del chains[:]
    await _open(ts, _person('user-y', 'team-y', 'team-1'), control, frames)
    await _open(ts, _sys_admin(), control, frames)

    assert chains == [('user-y', 'org-1', 'team-y'), ('user-sys', 'org-1', None)]
