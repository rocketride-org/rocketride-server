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

"""Rooted task addresses: ``address.parse_target`` and ``TaskServer.resolve_target`` (plan 2.2, 2.5, 3.2; C.32).

The target grammar ``[<root>/]developerId.pipelineId[.source][:<version>]``
reads its root through ``roots.parse_root``: every root a task address takes,
the refused and retired ones, and every bad version form. The resolver walks
the whole ladder for a bare address and exactly one rung for a rooted one,
never falling through; a scoped key's frozen team refuses every other team
root; the org rung walks the active org only (C.35), and a pinned version
is served by a control of its own beside the published one (C.36).
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock

import pytest

from ai.modules.task.address import (
    TEAM_OPTION_RETIRED,
    Address,
    Target,
    format_target,
    parse_target,
    refuse_team_option,
)
from ai.modules.task import task_engine, task_server
from ai.modules.task.task_control import RESOLVE_ATTACH, RESOLVE_READ, RESOLVE_START, DeploymentRef
from ai.modules.task.task_server import LeftCopy
from ai.modules.task.types import SessionChanged, TaskError, TaskPermissionDenied

from . import test_task_engine_sharing as sharing
from .test_security_matrix_identity import _account, _control, _server
from .test_task_engine_sharing import ADDRESS, _caller, _pipeline, _resolve

# The runtime-model fixtures, shared with the engine-sharing tests
catalog = sharing.catalog
deployments = sharing.deployments
engines = sharing.engines
serving = sharing.serving

CONTROL = '1234abcd' * 4
DOTTED = Address('acme', 'docBrain', 'parsePDF')

# =============================================================================
# THE GRAMMAR
# =============================================================================


@pytest.mark.parametrize(
    ('text', 'expected'),
    [
        ('acme.docBrain.parsePDF', Target('none', '', False, DOTTED, None)),
        ('acme.docBrain', Target('none', '', False, Address('acme', 'docBrain', None), None)),
        ('@spec/acme.docBrain.parsePDF', Target('spec', '', False, DOTTED, None)),
        ('@me/acme.docBrain.parsePDF', Target('me', '', False, DOTTED, None)),
        ('@ME/acme.docBrain.parsePDF', Target('me', '', False, DOTTED, None)),
        ('@Development/acme.docBrain.parsePDF', Target('team', 'Development', False, DOTTED, None)),
        ('=team/t1/acme.docBrain.parsePDF', Target('team', 't1', True, DOTTED, None)),
        ('=TEAM/t1/acme.docBrain.parsePDF', Target('team', 't1', True, DOTTED, None)),
        ('@org/acme.docBrain.parsePDF', Target('org', '', False, DOTTED, None)),
        ('=org/o1/acme.docBrain.parsePDF', Target('org', 'o1', True, DOTTED, None)),
        ('@public/acme.docBrain.parsePDF', Target('public', '', False, DOTTED, None)),
        (f'=control/{CONTROL}', Target('control', CONTROL, True, None, None)),
        ('acme.docBrain.parsePDF:12', Target('none', '', False, DOTTED, 12)),
        ('@Development/acme.docBrain.parsePDF:3', Target('team', 'Development', False, DOTTED, 3)),
        # Normalization runs first: one location, one decision
        ('\\=team\\t1\\acme.docBrain.parsePDF', Target('team', 't1', True, DOTTED, None)),
        ('/=team/t1/acme.docBrain.parsePDF', Target('team', 't1', True, DOTTED, None)),
        ('=team//t1/acme.docBrain.parsePDF', Target('team', 't1', True, DOTTED, None)),
    ],
)
def test_every_root_a_task_address_takes_parses(text, expected):
    assert parse_target(text) == expected


@pytest.mark.parametrize(
    ('text', 'message'),
    [
        ('=user/u1/acme.docBrain.parsePDF', 'not a task root'),
        ('@me', 'names no address'),
        ('=team/t1', 'names no address'),
        ('@me/acme.docBrain/parsePDF', 'one dotted address follows the root'),
        ('@me/acme', 'not developerId.pipelineId'),
        ('acme.docBrain.parsePDF.extra', 'not developerId.pipelineId'),
        (f'=control/{CONTROL}/acme.docBrain', 'nothing may follow'),
        ('=control/abc', '32 lowercase hex'),
        ('=bogus/x/acme.docBrain', 'Unknown id root'),
        ('@/Team/Dev/acme.docBrain', "'@' needs a root"),
        ('@me/@x/acme.docBrain', 'reserved for roots'),
        ('', 'required'),
    ],
)
def test_every_refused_root_and_form_is_invalid_argument(text, message):
    with pytest.raises(TaskError) as excinfo:
        parse_target(text)
    assert excinfo.value.code == TaskError.INVALID_ARGUMENT and excinfo.value.field == 'token'
    assert message in str(excinfo.value)


@pytest.mark.parametrize(
    ('text', 'message'),
    [
        ('@team/Development/acme.docBrain', '@team/ is retired: write @<team>/<address> or =team/<tid>/<address>'),
        ('@TEAM/t1/acme.docBrain', '@team/ is retired'),
        ('@user/acme.docBrain', '@user is retired: write @me/<address>'),
    ],
)
def test_the_retired_spellings_name_their_replacement(text, message):
    with pytest.raises(TaskError) as excinfo:
        parse_target(text)
    assert excinfo.value.code == TaskError.INVALID_ARGUMENT and message in str(excinfo.value)


@pytest.mark.parametrize('bad', [':', ':0', ':01', ':-1', ':+2', ':v2', ':1.5', ':1:2', ': 1', ':1 '])
def test_every_bad_version_form_is_refused_on_the_version_field(bad):
    with pytest.raises(TaskError) as excinfo:
        parse_target(f'@me/acme.docBrain{bad}')
    assert (excinfo.value.code, excinfo.value.field) == (TaskError.INVALID_ARGUMENT, 'version')


@pytest.mark.parametrize(
    'text',
    [
        'acme.docBrain.parsePDF',
        '@me/acme.docBrain',
        '@Development/acme.docBrain.parsePDF:7',
        '=team/t1/acme.docBrain',
        '=org/o1/acme.docBrain',
        '@public/acme.docBrain:2',
        f'=control/{CONTROL}',
    ],
)
def test_format_target_writes_back_what_parse_target_read(text):
    assert format_target(parse_target(text)) == text


def test_a_root_word_is_written_in_lowercase_and_a_name_as_given():
    assert format_target(parse_target('@ME/acme.docBrain')) == '@me/acme.docBrain'
    assert format_target(parse_target('=TEAM/t1/acme.docBrain')) == '=team/t1/acme.docBrain'
    assert parse_target('@development/acme.docBrain').root_text == '@development'


def test_with_source_replaces_the_third_segment_and_keeps_the_root():
    target = parse_target('@Development/acme.docBrain:3').with_source('webhook_1')
    assert format_target(target) == '@Development/acme.docBrain.webhook_1:3'
    assert parse_target('acme.docBrain.chat').with_source('') == parse_target('acme.docBrain.chat')
    with pytest.raises(TaskError):
        parse_target('acme.docBrain').with_source('bad.source')
    with pytest.raises(TaskError):
        parse_target(f'=control/{CONTROL}').with_source('chat')


def test_the_retired_team_option_is_refused_by_name():
    refuse_team_option({'name': ADDRESS})
    refuse_team_option({'name': ADDRESS, 'team': None})
    refuse_team_option({'name': ADDRESS, 'team': ''})
    with pytest.raises(TaskError) as excinfo:
        refuse_team_option({'name': ADDRESS, 'team': 'team-1'})
    assert (excinfo.value.field, str(excinfo.value)) == ('team', TEAM_OPTION_RETIRED)


# =============================================================================
# ONE RUNG PER ROOT
# =============================================================================


async def _attach(ts, target, account, require='task.monitor'):
    """The control ``resolve_target`` attaches to: registered controls only."""
    return (await ts.resolve_target(account, target, require, mode=RESOLVE_ATTACH)).control


async def test_each_root_walks_only_its_rung_and_never_falls_through():
    """Every rung has a live control; each root answers with its own and nothing else."""
    ts = _server()
    spec = _control(ts, run_kind='dev')
    me = _control(ts, run_kind='deploy', owner_kind='user')
    team = _control(ts, run_kind='deploy', owner_kind='team', team_id='team-1')
    caller = _account()
    address = spec.address

    assert await _attach(ts, address, caller) is spec
    assert await _attach(ts, f'@spec/{address}', caller) is spec
    assert await _attach(ts, f'@me/{address}', caller) is me
    assert await _attach(ts, f'=team/team-1/{address}', caller) is team
    assert await _attach(ts, f'@dev/{address}', caller) is team
    with pytest.raises(TaskError) as excinfo:
        await _attach(ts, f'@public/{address}', caller)
    assert excinfo.value.code == TaskError.NOT_REGISTERED and excinfo.value.rungsTried == ['@public']


async def test_a_rooted_miss_names_the_one_rung_as_written():
    ts = _server()
    _control(ts, run_kind='dev')
    with pytest.raises(TaskError) as excinfo:
        await _attach(ts, '@Dev/acme.docBrain.parsePDF', _account())
    assert excinfo.value.rungsTried == ['@Dev'] and '@Dev' in str(excinfo.value)
    with pytest.raises(TaskError) as excinfo:
        await _attach(ts, '@me/acme.docBrain.parsePDF', _account())
    assert excinfo.value.rungsTried == ['@me']


async def test_a_team_root_needs_membership():
    ts = _server()
    _control(ts, run_kind='deploy', owner_kind='team', team_id='team-2')
    with pytest.raises(PermissionError, match='not a member'):
        await _attach(ts, '=team/team-2/acme.docBrain.parsePDF', _account())
    with pytest.raises(PermissionError, match='not a member'):
        await _attach(ts, '@Production/acme.docBrain.parsePDF', _account())


async def test_a_scoped_keys_frozen_team_refuses_any_other_team_root():
    """A key with an endpoints scope resolves through its frozen team only, by id or by name."""
    ts = _server()
    own = _control(ts, run_kind='deploy', owner_kind='team', team_id='team-1')
    _control(ts, run_kind='deploy', owner_kind='team', team_id='team-2')
    scoped = _account(endpoints=[own.address])

    assert await _attach(ts, f'=team/team-1/{own.address}', scoped, 'task.data') is own
    assert await _attach(ts, f'@Dev/{own.address}', scoped, 'task.data') is own
    with pytest.raises(PermissionError, match='frozen to its own team'):
        await _attach(ts, f'=team/team-2/{own.address}', scoped, 'task.data')
    with pytest.raises(PermissionError, match='frozen to its own team'):
        await _attach(ts, f'@Production/{own.address}', scoped, 'task.data')


async def test_a_scoped_key_never_reaches_spec_even_by_root():
    ts = _server()
    dev = _control(ts, run_kind='dev')
    with pytest.raises(TaskError) as excinfo:
        await _attach(ts, f'@spec/{dev.address}', _account(endpoints=[dev.address]), 'task.data')
    assert excinfo.value.code == TaskError.NOT_REGISTERED and excinfo.value.rungsTried == ['@spec']


async def test_org_roots_walk_the_org_rung_of_the_active_org_only():
    """``@org/`` and the active org's ``=org/<oid>/`` walk the org rung alone (C.35); another org is refused."""
    ts = _server()
    org = _control(ts, run_kind='deploy', owner_kind='org', team_id='')
    assert org.index_key == f'org.org-1.user-a.{org.address}'
    for root in ('@org', '@ORG', '=org/org-1'):
        assert await _attach(ts, f'{root}/{org.address}', _account(), 'task.data') is org
    with pytest.raises(TaskError) as excinfo:
        await _attach(ts, '@org/acme.docBrain.other', _account(), 'task.data')
    assert excinfo.value.code == TaskError.NOT_REGISTERED and excinfo.value.rungsTried == ['@org']
    with pytest.raises(PermissionError, match='active org'):
        await _attach(ts, '=org/org-9/acme.docBrain.parsePDF', _account())


async def test_a_user_root_names_nobody_elses_control():
    ts = _server()
    _control(ts, run_kind='deploy', owner_kind='user', user_id='user-b')
    with pytest.raises(TaskError) as excinfo:
        await _attach(ts, '=user/user-b/acme.docBrain.parsePDF', _account())
    assert excinfo.value.code == TaskError.INVALID_ARGUMENT


async def test_a_control_id_goes_through_the_same_entry_and_is_re_checked():
    ts = _server()
    mine = _control(ts, run_kind='dev')
    assert await _attach(ts, mine.control_id, _account()) is mine
    with pytest.raises(PermissionError, match='not your control'):
        await _attach(ts, mine.control_id, _account(user_id='user-b'))


async def test_an_unknown_mode_is_a_programming_error():
    with pytest.raises(ValueError, match='Unknown resolution mode'):
        await _server().resolve_target(_account(), 'acme.docBrain.parsePDF', 'task.data', mode='guess')


# =============================================================================
# VERSIONS: pinned on the rung the target picks (C.36)
# =============================================================================


def _team_reader(perms):
    """A member of team-1 holding ``perms`` there."""
    account = _caller(teams=('team-1',))
    account.organization['teams'][0]['permissions'] = list(perms)
    return account


async def test_a_version_on_spec_is_refused(catalog, engines, deployments):
    with pytest.raises(TaskError) as excinfo:
        await _resolve(_server(), f'@spec/{ADDRESS}:1', _caller(), 'task.data')
    assert excinfo.value.field == 'version' and 'no version' in str(excinfo.value)


def _rail(deployments, version, state='ready'):
    """Put ``version`` of acme.docBrain on the registry rail in ``state``, with its artifact."""
    deployments.states[('org-1', 'acme.docBrain', version)] = state
    deployments.artifacts[('org-1', 'acme.docBrain', version)] = _pipeline(instructions=[f'v{version}'])


async def test_the_published_version_is_an_ordinary_call(catalog, engines, deployments):
    """Plan 3.2: the rung's published version is the rung's own control, unpinned."""
    deployments.deploy('=team/team-1', version=2)
    ts = _server()
    published = await _resolve(ts, ADDRESS, _team_reader(['task.data']), 'task.data')
    for target in (f'{ADDRESS}:2', f'=team/team-1/{ADDRESS}:2', f'@Team-1/{ADDRESS}:2'):
        assert await _resolve(ts, target, _team_reader(['task.data']), 'task.data') is published, target
    assert (published.version, published.pinned, published.index_key) == (2, False, f'team.team-1.user-a.{ADDRESS}')


async def test_another_version_needs_task_control_on_the_team(catalog, engines, deployments):
    """C.36: a pinned version is a control of its own beside the published one, under the rung's deployment."""
    deployments.deploy('=team/team-1', version=2)
    _rail(deployments, 1, 'private')
    ts = _server()
    with pytest.raises(PermissionError, match='task.control'):
        await _resolve(ts, f'{ADDRESS}:1', _team_reader(['task.data']), 'task.data')
    controller = _team_reader(['task.data', 'task.control'])
    pinned = await _resolve(ts, f'{ADDRESS}:1', controller, 'task.data')
    assert (pinned.version, pinned.pinned, pinned.rung) == (1, True, 'team')
    assert pinned.index_key == f'team.team-1.user-a.{ADDRESS}:1'
    assert pinned.deployment.team_id == '=team/team-1' and pinned.pipeline['components'][1]['config'] == {
        'instructions': ['v1']
    }
    # The rung table's attribution, as the published control's
    assert (pinned.owner_id, pinned.userId, pinned.teamId, pinned.env_team) == ('team-1', 'user-a', 'team-1', 'team-1')

    # It coexists with the published-version control and attaches on the next call
    published = await _resolve(ts, ADDRESS, controller, 'task.data')
    assert published is not pinned and not published.pinned and published.version == 2
    assert await _resolve(ts, f'{ADDRESS}:1', controller, 'task.data') is pinned
    assert await _attach(ts, f'{ADDRESS}:1', controller, 'task.data') is pinned
    assert await _attach(ts, ADDRESS, controller, 'task.data') is published

    with pytest.raises(TaskError) as excinfo:
        await _resolve(ts, f'{ADDRESS}:9', controller, 'task.data')
    assert excinfo.value.code == TaskError.NOT_REGISTERED and 'no version 9' in str(excinfo.value)


async def test_the_store_serves_only_ready_versions(catalog, engines, deployments):
    deployments.publish(version=2)
    _rail(deployments, 1, 'private')
    _rail(deployments, 3, 'ready')
    stranger = _caller('user-z', dev_team='team-z', teams=('team-z',), org='org-2', developer_id='globex')
    ts = _server()
    with pytest.raises(PermissionError, match='only ready versions'):
        await _resolve(ts, f'@public/{ADDRESS}:1', stranger, 'task.data')
    pinned = await _resolve(ts, f'@public/{ADDRESS}:3', stranger, 'task.data')
    assert pinned.index_key == f'public.user-z.{ADDRESS}:3' and pinned.pinned
    assert (pinned.owner_id, pinned.orgId, pinned.teamId) == ('user-z', 'org-2', '')


async def test_a_failed_version_is_never_started_or_read_by_name(catalog, engines, deployments):
    """A version whose deploy failed is served by no rung, so a call naming it is refused on every mode."""
    deployments.deploy('=team/team-1', version=2)
    _rail(deployments, 1, 'failed')
    controller = _team_reader(['task.data', 'task.control'])
    ts = _server()
    for mode in (RESOLVE_START, RESOLVE_READ):
        with pytest.raises(TaskError) as excinfo:
            await ts.resolve_target(controller, f'{ADDRESS}:1', 'task.data', mode=mode)
        assert excinfo.value.code == TaskError.NOT_REGISTERED, mode
        assert 'failed' in str(excinfo.value) and excinfo.value.rungsTried == ['@team'], mode
    assert list(ts._task_control) == []


async def test_a_caller_who_may_not_use_a_version_learns_nothing_of_its_deploy_failing(catalog, engines, deployments):
    """A member without task.control, naming a failed version, gets the refusal a healthy version gets them."""
    deployments.deploy('=team/team-1', version=2)
    _rail(deployments, 1, 'failed')
    _rail(deployments, 3, 'private')
    reader = _team_reader(['task.data'])
    ts = _server()
    refusals = []
    for version in (1, 3):
        with pytest.raises(Exception) as excinfo:
            await _resolve(ts, f'{ADDRESS}:{version}', reader, 'task.data')
        refusals.append(excinfo.value)
    failed, healthy = refusals
    assert type(failed) is type(healthy) and isinstance(failed, PermissionError)
    assert getattr(failed, 'code', None) == getattr(healthy, 'code', None)
    assert str(failed) == str(healthy).replace('Version 3', 'Version 1')
    assert 'fail' not in str(failed)
    assert list(ts._task_control) == []


async def test_a_public_caller_naming_a_failed_version_gets_the_not_ready_refusal(catalog, engines, deployments):
    """On @public a failed version is refused as any version that is not ready, never named as failed."""
    deployments.publish(version=2)
    _rail(deployments, 1, 'failed')
    stranger = _caller('user-z', dev_team='team-z', teams=('team-z',), org='org-2', developer_id='globex')
    with pytest.raises(PermissionError, match='only ready versions') as excinfo:
        await _resolve(_server(), f'@public/{ADDRESS}:1', stranger, 'task.data')
    assert 'fail' not in str(excinfo.value)


async def test_a_deleted_versions_live_pinned_run_is_not_reached_by_name(catalog, engines, deployments):
    """A version leaves the rail on delete: a call naming it is refused, though a pinned run of it still runs."""
    deployments.deploy('=team/team-1', version=2)
    _rail(deployments, 1, 'ready')
    controller = _team_reader(['task.data', 'task.control'])
    ts = _server()
    pinned = await _resolve(ts, f'{ADDRESS}:1', controller, 'task.data')
    assert pinned.live and pinned.version == 1

    # The delete forgets the version on the rail; the run it started is not stopped by it
    del deployments.states[('org-1', 'acme.docBrain', 1)]
    del deployments.artifacts[('org-1', 'acme.docBrain', 1)]
    with pytest.raises(TaskError) as excinfo:
        await _resolve(ts, f'{ADDRESS}:1', controller, 'task.data')
    assert excinfo.value.code == TaskError.NOT_REGISTERED and 'no version 1' in str(excinfo.value)
    assert (await _resolve(ts, ADDRESS, controller, 'task.data')).version == 2


async def test_the_store_never_runs_a_version_that_declares_roots(catalog, engines, deployments):
    """Plan 2.5: a version selector reaches the store's ready versions, never one that declares roots."""
    deployments.publish(version=2)
    _rail(deployments, 3, 'ready')
    deployments.artifacts[('org-1', 'acme.docBrain', 3)]['roots'] = ['@Development/kb']
    stranger = _caller('user-z', dev_team='team-z', teams=('team-z',), org='org-2', developer_id='globex')
    ts = _server()
    with pytest.raises(PermissionError, match='declares roots'):
        await _resolve(ts, f'@public/{ADDRESS}:3', stranger, 'task.data')
    assert list(ts._task_control) == []


async def test_a_scoped_key_reads_a_pinned_version_only_on_its_endpoints(catalog, engines, deployments):
    """A read of a pinned version (the interface map) holds a scoped key to its endpoints, as a start does."""
    deployments.deploy('=team/team-1', version=2)
    _rail(deployments, 1, 'private')
    controller = _team_reader(['task.data', 'task.control'])
    controller.endpoints = ['acme.other.webhook_1']
    ts = _server()
    with pytest.raises(PermissionError):
        await ts.resolve_target(controller, f'{ADDRESS}:1', 'task.data', mode=RESOLVE_READ)
    controller.endpoints = [ADDRESS]
    resolution = await ts.resolve_target(controller, f'{ADDRESS}:1', 'task.data', mode=RESOLVE_READ)
    assert resolution.pin.version == 1 and resolution.artifact is not None


async def test_a_version_on_a_bare_address_is_pinned_on_the_rung_the_ladder_picks(catalog, engines, deployments):
    """Plan 3.2: the ladder picks the rung (skipping @spec) and pins the version there; a refusal there is final."""
    deployments.deploy('=user/user-a', version=2, billing='team-1')
    _rail(deployments, 1, 'private')
    ts = _server()
    played = await sharing._start(ts, _pipeline(), user='user-a')
    pinned = await _resolve(ts, f'{ADDRESS}:1', _caller(), 'task.data')
    assert pinned is not played and pinned.index_key == f'me.user-a.{ADDRESS}:1'
    assert (pinned.teamId, pinned.env_team) == ('team-1', 'team-1')

    # Team-1 serves v2 and the store serves v1 ready: a member without
    # task.control on team-1 is refused there, never sent on to the store
    other = _server()
    deployments.deployments.clear()
    deployments.deploy('=team/team-1', version=2)
    deployments.publish(version=1)
    with pytest.raises(PermissionError, match='task.control'):
        await _resolve(other, f'{ADDRESS}:1', _team_reader(['task.data']), 'task.data')
    assert list(other._task_control) == []


async def test_a_pinned_version_on_the_org_rung_needs_an_org_admin(catalog, engines, deployments):
    deployments.deploy('=org/org-1', version=2)
    _rail(deployments, 1, 'private')
    ts = _server()
    member = _caller(teams=('team-1',))
    assert (await _resolve(ts, f'@org/{ADDRESS}:2', member, 'task.data')).rung == 'org'
    with pytest.raises(PermissionError, match='task.control'):
        await _resolve(ts, f'@org/{ADDRESS}:1', member, 'task.data')
    admin = _caller(teams=('team-1',))
    admin.organization['permissions'] = ['org.admin']
    pinned = await _resolve(ts, f'@org/{ADDRESS}:1', admin, 'task.data')
    assert pinned.index_key == f'org.org-1.user-a.{ADDRESS}:1' and pinned.owner_kind == 'org'


async def test_a_version_on_a_rung_with_nothing_published_is_not_registered(catalog, engines, deployments):
    deployments.deploy('=team/team-1', version=2)
    with pytest.raises(TaskError) as excinfo:
        await _resolve(_server(), f'@me/{ADDRESS}:2', _caller(), 'task.data')
    assert excinfo.value.code == TaskError.NOT_REGISTERED and excinfo.value.rungsTried == ['@me']


# =============================================================================
# READ: the decision without acting
# =============================================================================


async def test_read_answers_the_publication_and_starts_nothing(catalog, engines, deployments):
    deployments.deploy('=team/team-1', version=2, pipeline=_pipeline(name='Version two'))
    ts = _server()
    resolution = await ts.resolve_target(_caller(), f'@Team-1/{ADDRESS}', 'task.data', mode=RESOLVE_READ)
    assert resolution.control is None and resolution.pin.rung == 'team' and resolution.pin.version == 2
    assert resolution.target == parse_target(f'@Team-1/{ADDRESS}')
    # The pinned version's artifact, read server-side, rides the answer
    assert resolution.artifact['name'] == 'Version two'
    assert list(ts._task_control) == []


def _without(source):
    """The webhook -> prompt artifact without component ``source``."""
    pipeline = _pipeline()
    pipeline['components'] = [c for c in pipeline['components'] if c['id'] != source]
    return pipeline


async def test_a_pinned_version_read_carries_its_artifact_and_takes_the_start_decision(catalog, engines, deployments):
    """A read of a pinned version answers with that version's artifact (the interfaces verb reads it), and a
    version without the named source is not served on read as on start.
    """
    deployments.deploy('=team/team-1', version=2)
    _rail(deployments, 1, 'private')
    ts = _server()
    controller = _team_reader(['task.data', 'task.control'])
    resolution = await ts.resolve_target(controller, f'{ADDRESS}:1', 'task.data', mode=RESOLVE_READ)
    assert resolution.control is None and resolution.pin.version == 1
    assert resolution.artifact['components'][1]['config'] == {'instructions': ['v1']}
    assert list(ts._task_control) == []

    deployments.artifacts[('org-1', 'acme.docBrain', 1)] = _without('prompt_1')
    for mode in (RESOLVE_READ, RESOLVE_START):
        with pytest.raises(TaskError) as excinfo:
            await ts.resolve_target(controller, 'acme.docBrain.prompt_1:1', 'task.data', mode=mode)
        assert excinfo.value.code == TaskError.NOT_REGISTERED, mode


async def test_a_publication_without_the_named_source_yields_on_read_as_on_start(catalog, engines, deployments):
    """The personal publication ranks first but lacks ``prompt_1``: the read and the start both pass it for the
    team's, so the interface map describes the pipeline submit() runs (plan 3.6).
    """
    deployments.deploy('=user/user-a', version=1, pipeline=_without('prompt_1'))
    deployments.deploy('=team/team-1', version=2)
    ts = _server()
    target = 'acme.docBrain.prompt_1'

    resolution = await ts.resolve_target(_caller(), target, 'task.data', mode=RESOLVE_READ)
    assert resolution.control is None and (resolution.pin.rung, resolution.pin.version) == ('team', 2)
    assert list(ts._task_control) == []

    control = await _resolve(ts, target, _caller(), 'task.data')
    assert (control.rung, control.version, control.address) == ('team', 2, target)

    # The personal one still answers a source it has
    resolution = await ts.resolve_target(_caller(), ADDRESS, 'task.data', mode=RESOLVE_READ)
    assert (resolution.pin.rung, resolution.pin.version) == ('me', 1)


async def test_a_source_no_publication_has_is_not_registered_on_read_as_on_start(catalog, engines, deployments):
    deployments.deploy('=user/user-a', pipeline=_without('prompt_1'))
    ts = _server()
    for mode in (RESOLVE_READ, RESOLVE_START):
        with pytest.raises(TaskError) as excinfo:
            await ts.resolve_target(_caller(), 'acme.docBrain.prompt_1', 'task.data', mode=mode)
        assert excinfo.value.code == TaskError.NOT_REGISTERED, mode
    assert list(ts._task_control) == []


# =============================================================================
# AN AMBIGUOUS RUNG IS HELD AT ITS PLACE IN THE LADDER
# =============================================================================


def _two_live_team_sources(ts):
    """The caller's two live team-1 controls of acme.docBrain, one per source: a two-segment address is ambiguous there."""
    for source in ('webhook_1', 'prompt_1'):
        _control(ts, run_kind='deploy', owner_kind='team', team_id='team-1', source=source)


async def test_an_ambiguous_team_rung_that_answers_first_needs_a_source(catalog, engines, deployments):
    """Nothing ranks before the team rung (a later @public publication does not count): the refusal stands."""
    deployments.publish()
    ts = _server()
    _two_live_team_sources(ts)
    for mode in (RESOLVE_READ, RESOLVE_START):
        with pytest.raises(TaskError) as excinfo:
            await ts.resolve_target(_caller(), 'acme.docBrain', 'task.data', mode=mode)
        assert excinfo.value.code == TaskError.SOURCE_REQUIRED, mode
        assert excinfo.value.sources == ['prompt_1', 'webhook_1']


async def test_a_version_call_passes_over_another_versions_live_sources(catalog, engines, deployments):
    """A source-less ``:2`` on the rung's published version: version 1's two live sources are passed over before
    a source is chosen, and never answer it; once they are gone version 2 starts. (A live run of version 1 under
    the address is repointed by the call: the repoint cases below.)
    """
    deployments.deploy('=team/team-1', version=2)
    ts = _server()
    old = [
        _control(ts, run_kind='deploy', owner_kind='team', team_id='team-1', source=s)
        for s in ('webhook_1', 'prompt_1')
    ]
    from ai.account.pipe_deploy import resolve_pins

    reader = _team_reader(['task.data'])
    # Runs of the team's publication, as its start stamps them
    [published] = (await resolve_pins('pipe', reader, 'acme.docBrain', rungs=('team',), teams=('team-1',))).pins
    for control in old:
        control.version = 1
        control.deployment = published.deployment

    resolution = await ts.resolve_target(reader, 'acme.docBrain:2', 'task.data', mode=RESOLVE_READ)
    assert resolution.control is None and resolution.pin.version == 2

    # Without a version the address is the published version's default, webhook_1: its version 1 run is the
    # one a start moves to version 2, so a read describes version 2; prompt_1's run is no source of it
    resolution = await ts.resolve_target(reader, '=team/team-1/acme.docBrain', 'task.data', mode=RESOLVE_READ)
    assert resolution.control is None and resolution.pin.version == 2

    for control in old:
        ts._unregister_control(control)
    control = await _resolve(ts, 'acme.docBrain:2', reader, 'task.data')
    assert (control.version, control.pinned, control.address) == (2, False, ADDRESS)


async def test_an_ambiguous_later_rung_never_blocks_an_earlier_publication(catalog, engines, deployments):
    """A personal publication ranks before the team rung: it answers the read and the start, the team's two
    live sources notwithstanding (plan 3.2: the ladder's order, a pin before a control of a later rung).
    """
    deployments.deploy('=user/user-a')
    ts = _server()
    _two_live_team_sources(ts)

    resolution = await ts.resolve_target(_caller(), 'acme.docBrain', 'task.data', mode=RESOLVE_READ)
    assert resolution.control is None and resolution.pin.rung == 'me'

    control = await _resolve(ts, 'acme.docBrain', _caller(), 'task.data')
    assert control.rung == 'me' and control.address == ADDRESS

    # A rooted address walks only its rung: the team root is still ambiguous
    with pytest.raises(TaskError) as excinfo:
        await ts.resolve_target(_caller(), '=team/team-1/acme.docBrain', 'task.data', mode=RESOLVE_READ)
    assert excinfo.value.code == TaskError.SOURCE_REQUIRED


# =============================================================================
# A PROMOTION REPOINTS THE CALLER'S RUN ON ITS NEXT CALL (plan 7.2)
# =============================================================================


def _promote(deployments, version, instructions):
    """The publisher moves team-1's rung of acme.docBrain to ``version``, whose prompt says ``instructions``."""
    deployments.deploy('=team/team-1', version=version, pipeline=_pipeline(instructions=[instructions]))


def _claimed(ts, control, trace_id):
    """A request tree claimed for ``control`` as the data door claims one; its recorded owner."""
    from types import SimpleNamespace

    from ai.modules.task.commands.cmd_data import DataCommands

    DataCommands._claim(SimpleNamespace(_server=ts, _connection_id=1), control, trace_id, control.publication())
    return ts.trace_owners.owner(trace_id)


def _instructions(control):
    prompt = next(c for c in control.pipeline['components'] if c['id'] == 'prompt_1')
    return prompt['config'].get('instructions')


async def test_a_promotion_repoints_the_callers_run_on_its_next_call(catalog, engines, deployments):
    """Before: refused as superseded until version 1's run stopped. Now the same control answers on version 2."""
    _promote(deployments, 1, 'v1')
    ts = _server()
    reader = _team_reader(['task.data'])
    first = await _resolve(ts, ADDRESS, reader, 'task.data')
    assert first.version == 1 and _instructions(first) == ['v1']

    _promote(deployments, 2, 'v2')
    again = await _resolve(ts, ADDRESS, reader, 'task.data')

    assert again is first and first.control_id == again.control_id
    assert (first.version, first.pinned) == (2, False) and _instructions(first) == ['v2']
    assert list(ts._task_control) == [first.key]
    # Recorded as a restart is: who, which control, from and to which version
    lines = [call.args[0] for call in ts.debug_message.call_args_list]
    # (the move is "globals" on the same engine or "engine" when the new version's shape is another one)
    said = f'Task "{first.id}" repointed from version 1 to version 2 by user-a ('
    assert [line for line in lines if line.startswith(said)] in (
        [said + 'globals)'],
        [said + 'engine)'],
    )


async def test_a_repointed_runs_new_spec_is_never_seen_under_its_old_version(
    monkeypatch, catalog, engines, deployments
):
    """The version and listing go on with the spec: the swap's teardown awaits never show version 2's spec as 1."""
    from ai.modules.task.task_control import TaskControl

    _promote(deployments, 1, 'v1')
    ts = _server()
    reader = _team_reader(['task.data'])
    control = await _resolve(ts, ADDRESS, reader, 'task.data')

    put_spec = TaskControl.put_spec
    seen = []

    def observed(self, spec):
        put_spec(self, spec)
        # What a concurrent task list reads at the swap's first await
        if self is control:
            seen.append((self.version, _instructions(self)))

    monkeypatch.setattr(TaskControl, 'put_spec', observed)
    _promote(deployments, 2, 'v2')
    assert await _resolve(ts, ADDRESS, reader, 'task.data') is control

    assert seen == [(2, ['v2'])]


async def test_a_repointed_runs_usage_follows_the_version_that_answered(catalog, engines, deployments):
    """A request open on version 1 keeps version 1 on its usage; one opened after is version 2's; same payer, app."""
    _promote(deployments, 1, 'v1')
    ts = _server()
    reader = _team_reader(['task.data'])
    control = await _resolve(ts, ADDRESS, reader, 'task.data')
    open_on_v1 = _claimed(ts, control, 'trace-v1')
    billing, app_id = control.billing, control.app_id

    _promote(deployments, 2, 'v2')
    assert await _resolve(ts, ADDRESS, reader, 'task.data') is control
    opened_after = _claimed(ts, control, 'trace-v2')

    assert ts.trace_owners.owner('trace-v1').version == open_on_v1.version == 1
    assert opened_after.version == 2
    assert (opened_after.billing, opened_after.app_id) == (open_on_v1.billing, open_on_v1.app_id) == (billing, app_id)
    assert opened_after.team == open_on_v1.team


async def test_a_call_that_read_the_pointer_before_it_moved_again_repoints_nothing(catalog, engines, deployments):
    """The rung is read again under the start lock: a stale version is refused as superseded, never run backwards."""
    from ai.account.pipe_deploy import resolve_pins
    from ai.modules.task.address import Address

    _promote(deployments, 1, 'v1')
    ts = _server()
    reader = _team_reader(['task.data'])
    control = await _resolve(ts, ADDRESS, reader, 'task.data')
    _promote(deployments, 2, 'v2')
    # The rung's publication as a call read it, before the pointer moved again
    [stale] = (await resolve_pins('pipe', reader, 'acme.docBrain', rungs=('team',), teams=('team-1',))).pins
    assert stale.version == 2
    _promote(deployments, 3, 'v3')

    with pytest.raises(TaskError) as excinfo:
        await ts._start_from_pin(stale, Address('acme', 'docBrain', 'webhook_1'), reader, 'task.data')
    assert excinfo.value.reason == 'superseded' and control.version == 1 and _instructions(control) == ['v1']

    # The next call reads the pointer as it is
    assert await _resolve(ts, ADDRESS, reader, 'task.data') is control and control.version == 3


async def test_a_version_whose_spec_is_refused_leaves_the_run_on_its_version(catalog, engines, deployments):
    """The new version's checks run on a copy: a refusal reaches the caller and the control is untouched."""
    _promote(deployments, 1, 'v1')
    ts = _server()
    reader = _team_reader(['task.data'])
    control = await _resolve(ts, ADDRESS, reader, 'task.data')
    unmarked = _pipeline(instructions=['v2'])
    del unmarked['schema']
    deployments.deploy('=team/team-1', version=2, pipeline=unmarked)

    with pytest.raises(TaskError) as excinfo:
        await _resolve(ts, ADDRESS, reader, 'task.data')
    assert excinfo.value.code == TaskError.INVALID_ARGUMENT
    assert control.version == 1 and _instructions(control) == ['v1'] and control.restarting is None


async def test_a_source_that_drives_itself_is_not_repointed_and_the_refusal_says_what_to_do(
    catalog, engines, deployments
):
    """A listener, a poller or a scan keeps its version: the call is refused, telling the person to stop it."""
    _promote(deployments, 1, 'v1')
    ts = _server()
    controller = _team_reader(['task.data', 'task.control'])
    listener = await _resolve(ts, 'acme.docBrain.prompt_1', controller, 'task.data')
    assert listener.version == 1

    _promote(deployments, 2, 'v2')
    with pytest.raises(TaskError) as excinfo:
        await _resolve(ts, 'acme.docBrain.prompt_1', controller, 'task.data')

    assert excinfo.value.code == TaskError.ENGINE_UNAVAILABLE and excinfo.value.reason == 'superseded'
    assert str(excinfo.value).endswith('stop it and call it again to run the new version')
    assert listener.version == 1 and _instructions(listener) == ['v1']


async def test_a_run_that_drives_itself_is_not_repointed_to_a_version_where_its_source_takes_requests(
    catalog, engines, deployments
):
    """The run is read as well as the new version: a listener whose next version answers requests keeps running."""
    _promote(deployments, 1, 'v1')
    ts = _server()
    controller = _team_reader(['task.data', 'task.control'])
    listener = await _resolve(ts, 'acme.docBrain.prompt_1', controller, 'task.data')

    # Version 2 keeps the id prompt_1, its provider now one that takes requests
    answers_requests = _pipeline(instructions=['v2'])
    answers_requests['components'][1]['provider'] = 'rocketride.webhook'
    answers_requests['components'][1].pop('input')
    deployments.deploy('=team/team-1', version=2, pipeline=answers_requests)
    with pytest.raises(TaskError) as excinfo:
        await _resolve(ts, 'acme.docBrain.prompt_1', controller, 'task.data')

    assert excinfo.value.reason == 'superseded'
    assert listener.version == 1 and _instructions(listener) == ['v1']


async def test_a_call_naming_the_version_it_read_keeps_the_run_on_it(monkeypatch, catalog, engines, deployments):
    """A ``:1`` call that read version 1 as published, the rung promoted before it walked: the run stays on 1."""
    from ai.modules.task import task_server as task_server_module

    deployments.deploy('=user/user-a', version=1, pipeline=_pipeline(instructions=['v1']))
    ts = _server()
    control = await _resolve(ts, f'@me/{ADDRESS}', _caller(), 'task.data')
    assert control.version == 1

    read = task_server_module.resolve_pins
    reads = []

    async def promoted_after_the_first_read(*args, **kwargs):
        pins = await read(*args, **kwargs)
        reads.append(pins.first.version if pins.first else None)
        if len(reads) == 1:
            deployments.deploy('=user/user-a', version=2, pipeline=_pipeline(instructions=['v2']))
        return pins

    monkeypatch.setattr(task_server_module, 'resolve_pins', promoted_after_the_first_read)
    answered = await _resolve(ts, f'@me/{ADDRESS}:1', _caller(), 'task.data')

    assert reads[0] == 1
    assert answered is control and control.version == 1 and _instructions(control) == ['v1']


async def test_a_read_describes_the_version_a_start_would_move_the_run_to(catalog, engines, deployments):
    """Interface discovery reads what the next start runs: the promoted publication, the run itself not moved."""
    _promote(deployments, 1, 'v1')
    ts = _server()
    reader = _team_reader(['task.data'])
    control = await _resolve(ts, ADDRESS, reader, 'task.data')
    _promote(deployments, 2, 'v2')

    resolution = await ts.resolve_target(reader, ADDRESS, 'task.data', mode=RESOLVE_READ)

    assert resolution.control is None and resolution.pin.version == 2
    assert resolution.artifact['components'][1]['config'] == {'instructions': ['v2']}
    assert control.version == 1 and _instructions(control) == ['v1']


# =============================================================================
# A PROMOTION TO ANOTHER SOURCE: THE BARE NAME FOLLOWS THE PUBLISHED VERSION
# =============================================================================


def _renamed_source(instructions):
    """The webhook -> prompt pipeline whose source is ``webhook_2``: it has no ``webhook_1``."""
    pipeline = _pipeline(instructions=[instructions])
    pipeline['components'][0]['id'] = 'webhook_2'
    pipeline['components'][1]['input'][0]['from'] = 'webhook_2'
    pipeline['source'] = 'webhook_2'
    return pipeline


async def _moved_to_another_source(ts, deployments, reader):
    """Version 1's run on ``webhook_1`` (still live), then version 2's on ``webhook_2``, each started by the bare name."""
    _promote(deployments, 1, 'v1')
    old = await _resolve(ts, 'acme.docBrain', reader, 'task.data')
    deployments.deploy('=team/team-1', version=2, pipeline=_renamed_source('v2'))
    new = await _resolve(ts, 'acme.docBrain', reader, 'task.data')
    return old, new


async def test_a_promotion_to_another_source_moves_the_bare_name_to_it(catalog, engines, deployments):
    """The run of the version no longer published stays live and never makes the bare name ambiguous."""
    ts = _server()
    reader = _team_reader(['task.data'])
    old, new = await _moved_to_another_source(ts, deployments, reader)
    assert (old.address, old.version) == (ADDRESS, 1)
    assert (new.address, new.version) == ('acme.docBrain.webhook_2', 2)

    # Every later bare call, a read as a start, is answered by the published version's run
    for _ in range(2):
        assert await _resolve(ts, 'acme.docBrain', reader, 'task.data') is new
    resolution = await ts.resolve_target(reader, 'acme.docBrain', 'task.data', mode=RESOLVE_READ)
    assert resolution.control is new

    # The run of version 1 is untouched: registered, live, on its version, for the requests open on it
    assert ts._task_control.get(old.key) is old and old.live
    assert old.version == 1 and _instructions(old) == ['v1']
    assert sorted(ts._task_control) == sorted([old.key, new.key])


async def test_a_source_the_published_version_dropped_is_refused_as_any_absent_source(catalog, engines, deployments):
    """A call naming the source version 2 no longer has is not registered, its live version 1 run notwithstanding."""
    ts = _server()
    reader = _team_reader(['task.data'])
    await _moved_to_another_source(ts, deployments, reader)

    for address in (ADDRESS, 'acme.docBrain.never_there'):
        with pytest.raises(TaskError) as excinfo:
            await _resolve(ts, address, reader, 'task.data')
        assert (excinfo.value.code, excinfo.value.address) == (TaskError.NOT_REGISTERED, address)


async def test_a_rollback_moves_the_bare_name_back_to_the_earlier_versions_source(catalog, engines, deployments):
    """Version 1 published again: its run, still live, answers the bare name; version 2's no longer counts."""
    ts = _server()
    reader = _team_reader(['task.data'])
    old, new = await _moved_to_another_source(ts, deployments, reader)

    _promote(deployments, 1, 'v1')
    for _ in range(2):
        assert await _resolve(ts, 'acme.docBrain', reader, 'task.data') is old
    assert old.version == 1 and new.version == 2 and new.live

    # With version 1's run gone, the bare name starts version 1's source again
    await ts.stop_task(old.key)
    again = await _resolve(ts, 'acme.docBrain', reader, 'task.data')
    assert again is not new and (again.address, again.version) == (ADDRESS, 1)


# =============================================================================
# A BARE NAME MEANS THE DEFAULT SOURCE OF THE VERSION THE RUNG PUBLISHES
# =============================================================================


def _no_default():
    """The webhook -> prompt artifact with no ``source`` and both components marked as sources: it has no default."""
    pipeline = _pipeline()
    del pipeline['source']
    for component in pipeline['components']:
        component['config']['mode'] = 'Source'
    return pipeline


def _live_team_sources(ts, *sources, version=2):
    """The caller's live team-1 controls of acme.docBrain, one per source, each running ``version``."""
    controls = {}
    for source in sources:
        control = _control(ts, run_kind='deploy', owner_kind='team', team_id='team-1', source=source)
        control.version = version
        controls[source] = control
    return controls


async def _answer(ts, target, account, mode):
    """The control ``target`` resolves to in ``mode`` for ``account``, or the code of the refusal it meets."""
    try:
        return (await ts.resolve_target(account, target, 'task.data', mode=mode)).control
    except TaskError as e:
        return e.code


def _two_webhooks(default, instructions):
    """webhook_1 and webhook_2 both feed the prompt; ``default`` is the artifact's ``source``."""
    pipeline = _pipeline(
        instructions=[instructions], extra={'id': 'webhook_2', 'provider': 'rocketride.webhook', 'config': {}}
    )
    pipeline['components'][1]['input'].append({'lane': 'questions', 'from': 'webhook_2'})
    pipeline['source'] = default
    return pipeline


async def test_the_default_sources_run_answers_a_bare_name_among_several_live_sources(catalog, engines, deployments):
    """The published version's default is webhook_1: its run answers every verb, prompt_1's live run notwithstanding."""
    deployments.deploy('=team/team-1', version=2)
    ts = _server()
    live = _live_team_sources(ts, 'webhook_1', 'prompt_1')
    reader = _team_reader(['task.data'])

    for mode in (RESOLVE_READ, RESOLVE_START, RESOLVE_ATTACH):
        resolution = await ts.resolve_target(reader, 'acme.docBrain', 'task.data', mode=mode)
        assert resolution.control is live['webhook_1'], mode

    # The other live source is reached by naming it
    assert await _attach(ts, 'acme.docBrain.prompt_1', reader, 'task.data') is live['prompt_1']


async def test_a_call_naming_the_published_version_also_means_its_default_source(catalog, engines, deployments):
    """``:2`` on the published version is an ordinary call held to it: its default's run answers every verb."""
    deployments.deploy('=team/team-1', version=2)
    ts = _server()
    live = _live_team_sources(ts, 'webhook_1', 'prompt_1')
    reader = _team_reader(['task.data'])

    for target in ('acme.docBrain:2', '@Team-1/acme.docBrain:2'):
        for mode in (RESOLVE_READ, RESOLVE_START, RESOLVE_ATTACH):
            assert await _answer(ts, target, reader, mode) is live['webhook_1'], (target, mode)

    # A source named beside the version is still that source
    assert await _attach(ts, 'acme.docBrain.prompt_1:2', reader, 'task.data') is live['prompt_1']


def _promoted_after_the_version_is_read(monkeypatch, deployments, change='promote'):
    """
    Each call re-arms: version 2 is published, and the rung moves on once a read has seen version 2.

    Args:
        change: ``promote`` moves the rung to version 3; ``withdraw`` removes the publication.

    Returns:
        ``arm()``: publish version 2 again and change the rung on the next read of it.
    """
    from ai.modules.task import task_server as task_server_module

    read = task_server_module.resolve_pins
    armed = []

    async def promoting(*args, **kwargs):
        # The call reads version 2 as published; the publisher acts before the call reads the rung again
        pins = await read(*args, **kwargs)
        if armed and pins.first is not None and pins.first.version == 2:
            armed.clear()
            if change == 'promote':
                deployments.deploy('=team/team-1', version=3, pipeline=_pipeline(instructions=['v3']))
            else:
                del deployments.deployments[('org-1', '=team/team-1', 'acme.docBrain')]
        return pins

    def arm():
        deployments.deploy('=team/team-1', version=2)
        armed.append(True)

    monkeypatch.setattr(task_server_module, 'resolve_pins', promoting)
    return arm


@pytest.mark.parametrize('change', ['promote', 'withdraw'])
async def test_a_call_naming_the_published_version_keeps_its_default_across_a_promotion(
    monkeypatch, catalog, engines, deployments, change
):
    """``:2`` read version 2 as published, then the rung moved on: version 2's default still answers every verb."""
    ts = _server()
    live = _live_team_sources(ts, 'webhook_1', 'prompt_1')
    reader = _team_reader(['task.data'])
    arm = _promoted_after_the_version_is_read(monkeypatch, deployments, change)

    for target in ('acme.docBrain:2', '@Team-1/acme.docBrain:2'):
        for mode in (RESOLVE_READ, RESOLVE_START, RESOLVE_ATTACH):
            arm()
            assert await _answer(ts, target, reader, mode) is live['webhook_1'], (target, mode)


async def test_a_call_naming_the_published_version_never_reaches_another_source_across_a_promotion(
    monkeypatch, catalog, engines, deployments
):
    """Only prompt_1 runs version 2 and the rung moves to 3 mid-call: ``:2`` still means webhook_1, never prompt_1."""
    ts = _server()
    live = _live_team_sources(ts, 'prompt_1')
    controller = _team_reader(['task.data', 'task.control'])
    arm = _promoted_after_the_version_is_read(monkeypatch, deployments)

    # A read describes version 2's default, and runs nothing
    arm()
    resolution = await ts.resolve_target(controller, 'acme.docBrain:2', 'task.data', mode=RESOLVE_READ)
    assert resolution.control is None and resolution.pin.version == 2
    assert resolution.artifact.get('source') == 'webhook_1'

    # A start runs version 2's default; prompt_1's run is untouched
    arm()
    started = await _resolve(ts, 'acme.docBrain:2', controller, 'task.data')
    assert (started.source, started.version) == ('webhook_1', 2) and started is not live['prompt_1']

    # A named source still bypasses the default
    arm()
    assert await _attach(ts, 'acme.docBrain.prompt_1:2', controller, 'task.data') is live['prompt_1']


async def test_a_pipe_with_no_default_still_needs_a_source_among_several_live_ones(catalog, engines, deployments):
    """No ``source`` and no single marked source: two live sources of the published version are refused by name."""
    deployments.deploy('=team/team-1', version=2, pipeline=_no_default())
    ts = _server()
    _live_team_sources(ts, 'webhook_1', 'prompt_1')
    reader = _team_reader(['task.data'])

    for mode in (RESOLVE_READ, RESOLVE_START, RESOLVE_ATTACH):
        with pytest.raises(TaskError) as excinfo:
            await ts.resolve_target(reader, 'acme.docBrain', 'task.data', mode=mode)
        assert excinfo.value.code == TaskError.SOURCE_REQUIRED, mode
        assert excinfo.value.sources == ['prompt_1', 'webhook_1'], mode


async def test_a_pipe_with_no_default_answers_its_published_versions_one_live_source_on_every_verb(
    catalog, engines, deployments
):
    """No default, webhook_1 still on version 1 and prompt_1 on version 2: the published version's run answers an
    attach as it answers a read and a start; the version 1 run makes nothing ambiguous.
    """
    deployments.deploy('=team/team-1', version=2, pipeline=_no_default())
    ts = _server()
    live = _live_team_sources(ts, 'prompt_1')
    live.update(_live_team_sources(ts, 'webhook_1', version=1))
    reader = _team_reader(['task.data'])

    for mode in (RESOLVE_READ, RESOLVE_START, RESOLVE_ATTACH):
        resolution = await ts.resolve_target(reader, 'acme.docBrain', 'task.data', mode=mode)
        assert resolution.control is live['prompt_1'], mode

    # Two live sources of the published version itself still need a name, on an attach as on a start
    live['webhook_1'].version = 2
    for mode in (RESOLVE_START, RESOLVE_ATTACH):
        with pytest.raises(TaskError) as excinfo:
            await ts.resolve_target(reader, 'acme.docBrain', 'task.data', mode=mode)
        assert excinfo.value.code == TaskError.SOURCE_REQUIRED, mode


async def test_a_refused_run_of_a_later_teams_published_version_never_blocks_an_earlier_publication(
    catalog, engines, deployments
):
    """No default on team-1, webhook_1 still on version 1 and prompt_1 on version 2, and a caller without
    task.control there: the personal publication ranks first and answers a read and a start; the team's refusal
    stands where the team's run would, and an attach still enforces it.
    """
    deployments.deploy('=user/user-a')
    deployments.deploy('=team/team-1', version=2, pipeline=_no_default())
    ts = _server()
    _live_team_sources(ts, 'prompt_1')
    _live_team_sources(ts, 'webhook_1', version=1)
    reader = _team_reader(['task.data'])

    # The personal publication answers before the team's refused run is reached (a refusal is the answer when not)
    answers = {}
    for mode in (RESOLVE_READ, RESOLVE_START):
        try:
            answers[mode] = await ts.resolve_target(reader, 'acme.docBrain', 'task.control', mode=mode)
        except PermissionError as e:
            answers[mode] = e
    read, start = answers[RESOLVE_READ], answers[RESOLVE_START]
    assert getattr(read, 'control', 'refused') is None and read.pin.rung == 'me', read
    started = getattr(start, 'control', None)
    assert (getattr(started, 'rung', None), getattr(started, 'address', None)) == ('me', ADDRESS), start

    # Reached, the refusal is raised: the team root on a read and a start, and the bare name on an attach
    for mode in (RESOLVE_READ, RESOLVE_START):
        with pytest.raises(PermissionError, match='task.control'):
            await ts.resolve_target(reader, '=team/team-1/acme.docBrain', 'task.control', mode=mode)
    ts._unregister_control(started)
    with pytest.raises(PermissionError, match='task.control'):
        await _attach(ts, 'acme.docBrain', reader, 'task.control')


async def test_an_attach_walks_on_past_a_rung_whose_live_runs_are_all_of_an_earlier_version(
    catalog, engines, deployments
):
    """No default, both team runs still on version 1 and none on version 2: the team rung has no run of the name,
    so an attach goes on to the caller's org run, as it would past a team rung with no run at all.
    """
    deployments.deploy('=team/team-1', version=2, pipeline=_no_default())
    ts = _server()
    _live_team_sources(ts, 'webhook_1', 'prompt_1', version=1)
    org = _control(ts, run_kind='deploy', owner_kind='org', team_id='', source='webhook_1')
    reader = _team_reader(['task.data'])

    assert await _answer(ts, 'acme.docBrain', reader, RESOLVE_ATTACH) is org


async def test_a_bare_name_starts_the_default_beside_a_live_run_of_another_source(catalog, engines, deployments):
    """Only prompt_1 runs: the bare name still means webhook_1 and starts it; prompt_1's run is untouched."""
    deployments.deploy('=team/team-1', version=2)
    ts = _server()
    prompt = _live_team_sources(ts, 'prompt_1')['prompt_1']
    reader = _team_reader(['task.data'])

    # Nothing runs the default: an attach finds nothing, a read describes the publication
    with pytest.raises(TaskError) as excinfo:
        await _attach(ts, 'acme.docBrain', reader, 'task.data')
    assert excinfo.value.code == TaskError.NOT_REGISTERED
    resolution = await ts.resolve_target(reader, 'acme.docBrain', 'task.data', mode=RESOLVE_READ)
    assert resolution.control is None and resolution.pin.version == 2

    # A start runs the default, and every later bare call answers with that run
    started = await _resolve(ts, 'acme.docBrain', reader, 'task.data')
    assert started is not prompt and (started.address, started.version) == (ADDRESS, 2)
    assert await _attach(ts, 'acme.docBrain', reader, 'task.data') is started

    # The other source's run is still registered and live, and its full address reaches it
    assert ts._task_control.get(prompt.key) is prompt and prompt.live
    assert await _attach(ts, 'acme.docBrain.prompt_1', reader, 'task.data') is prompt


async def test_a_key_scoped_to_the_default_reaches_it_by_the_bare_name(catalog, engines, deployments):
    """Another source's live run is passed over before the key's endpoints are checked, so it never refuses the call."""
    deployments.deploy('=team/team-1', version=2)
    ts = _server()
    prompt = _live_team_sources(ts, 'prompt_1')['prompt_1']
    scoped = _team_reader(['task.data'])
    scoped.endpoints = [ADDRESS]

    started = await _resolve(ts, 'acme.docBrain', scoped, 'task.data')
    assert started is not prompt and started.address == ADDRESS
    # The other source stays outside the key's scope by its own name
    with pytest.raises(PermissionError):
        await _resolve(ts, 'acme.docBrain.prompt_1', scoped, 'task.data')


async def test_a_later_teams_bare_name_means_its_own_publications_default(catalog, engines, deployments):
    """Both teams publish; the caller runs only team-2's prompt_1. Team-2's own default (webhook_1) decides there,
    as it does for a team-2 root, though team-1's publication is the one the ladder offers: the attach finds nothing.
    """
    deployments.deploy('=team/team-1', version=1)
    deployments.deploy('=team/team-2', version=3)
    ts = _server()
    prompt = _control(ts, run_kind='deploy', owner_kind='team', team_id='team-2', source='prompt_1')
    prompt.version = 3
    reader = _caller(teams=('team-1', 'team-2'))

    for target in ('acme.docBrain', '=team/team-2/acme.docBrain'):
        with pytest.raises(TaskError) as excinfo:
            await _attach(ts, target, reader, 'task.data')
        assert excinfo.value.code == TaskError.NOT_REGISTERED, target

    # The run is reached by its source's name
    assert await _attach(ts, 'acme.docBrain.prompt_1', reader, 'task.data') is prompt


async def test_a_later_teams_ambiguous_runs_are_read_among_its_own_published_version(catalog, engines, deployments):
    """Both teams publish; team-2's version 3 has no default, and the caller runs prompt_1 on it and webhook_1 still on
    version 2 there: team-2's own published version decides, so its one run of version 3 answers the bare attach.
    """
    deployments.deploy('=team/team-1', version=1)
    deployments.deploy('=team/team-2', version=3, pipeline=_no_default())
    ts = _server()
    current = _control(ts, run_kind='deploy', owner_kind='team', team_id='team-2', source='prompt_1')
    current.version = 3
    stale = _control(ts, run_kind='deploy', owner_kind='team', team_id='team-2', source='webhook_1')
    stale.version = 2
    reader = _caller(teams=('team-1', 'team-2'))

    for target in ('acme.docBrain', '=team/team-2/acme.docBrain'):
        assert await _answer(ts, target, reader, RESOLVE_ATTACH) is current, target


async def test_on_the_me_rung_a_bare_name_also_means_the_default(catalog, engines, deployments):
    """The personal publication's default is webhook_1: a live personal run of prompt_1 does not answer the bare name."""
    deployments.deploy('=user/user-a', version=1)
    ts = _server()
    prompt = _control(ts, run_kind='deploy', owner_kind='user', source='prompt_1')

    started = await _resolve(ts, 'acme.docBrain', _caller(), 'task.data')
    assert started is not prompt and (started.rung, started.address) == ('me', ADDRESS)
    assert await _resolve(ts, 'acme.docBrain.prompt_1', _caller(), 'task.data') is prompt


async def test_a_promotion_that_changes_the_default_moves_the_bare_name_to_it(catalog, engines, deployments):
    """Both versions have both webhooks and version 2's default is webhook_2: the bare name starts it there."""
    ts = _server()
    reader = _team_reader(['task.data'])
    deployments.deploy('=team/team-1', version=1, pipeline=_two_webhooks('webhook_1', 'v1'))
    first = await _resolve(ts, 'acme.docBrain', reader, 'task.data')
    assert (first.address, first.version) == (ADDRESS, 1)

    deployments.deploy('=team/team-1', version=2, pipeline=_two_webhooks('webhook_2', 'v2'))
    second = await _resolve(ts, 'acme.docBrain', reader, 'task.data')
    assert second is not first and (second.address, second.version) == ('acme.docBrain.webhook_2', 2)
    assert await _resolve(ts, 'acme.docBrain', reader, 'task.data') is second

    # webhook_1's run is reached by its name, and that call moves it to the published version
    assert await _resolve(ts, ADDRESS, reader, 'task.data') is first and first.version == 2

    # Both sources of the published version now run: the bare name is still its default's
    for mode in (RESOLVE_READ, RESOLVE_START, RESOLVE_ATTACH):
        assert (await ts.resolve_target(reader, 'acme.docBrain', 'task.data', mode=mode)).control is second, mode


@pytest.mark.parametrize(
    ('deployment', 'pinned', 'version', 'reads'),
    [
        (None, False, None, 0),
        ('published', True, 1, 0),
        ('published', False, None, 0),
        ('published', False, 1, 1),
    ],
    ids=['dev-run', 'named-version', 'no-version', 'published-me-run'],
)
async def test_only_a_published_me_run_reads_its_rung_once_per_call(monkeypatch, deployment, pinned, version, reads):
    """The @me rung is read (one publish-row read) only for a run of its published version: never a dev run's or a
    call naming :N, whose run keeps its version by name.
    """
    from types import SimpleNamespace

    from ai.account.pipe_deploy import Pin
    from ai.modules.task import task_server as task_server_module
    from ai.modules.task.task_control import DeploymentRef

    ref = DeploymentRef('org-1', '=user/user-a', 'docBrain')
    calls = []

    async def resolve_pins(kind, account_info, address, *, rungs, teams=None):
        calls.append((address, tuple(rungs)))
        return SimpleNamespace(pins=(Pin(rung='me', deployment=ref, version=2),))

    monkeypatch.setattr(task_server_module, 'resolve_pins', resolve_pins)
    control = SimpleNamespace(
        deployment=ref if deployment else None,
        pinned=pinned,
        version=version,
        rung='me',
        developer_id='acme',
        project_id='docBrain',
    )

    promoted = await _server()._promoted_pin(control, [], _caller())

    assert len(calls) == reads
    assert calls == ([('acme.docBrain', ('me',))] if reads else [])
    assert (promoted.version if promoted else None) == (2 if reads else None)


def _artifact_reads(monkeypatch, deployments, *, broken=False):
    """Count the deployment surface's artifact reads; ``broken`` fails each one as a missing or altered file does."""
    from ai.account.store import StorageError

    reads = []
    real = deployments.deployments_artifact

    async def deployments_artifact(org_id, project_id, version):
        # Every read is counted, a failed one too
        reads.append((org_id, project_id, version))
        if broken:
            raise StorageError(f'{project_id} v{version}: artifact sha256 mismatch - refusing to load')
        return await real(org_id, project_id, version)

    monkeypatch.setattr(deployments, 'deployments_artifact', deployments_artifact)
    return reads


async def test_an_unreadable_artifact_leaves_an_attach_to_the_callers_one_live_run(
    monkeypatch, catalog, engines, deployments
):
    """No default can be read: an attach answers the one live source; a start still meets the artifact's error."""
    from ai.account.store import StorageError
    from ai.modules.task import task_server as task_server_module

    deployments.deploy('=team/team-1', version=2)
    ts = _server()
    prompt = _live_team_sources(ts, 'prompt_1')['prompt_1']
    reads = _artifact_reads(monkeypatch, deployments, broken=True)
    warned = []
    monkeypatch.setattr(task_server_module, 'warning', lambda message: warned.append(message))
    reader = _team_reader(['task.data', 'task.monitor'])

    # A stop, a monitor or a status by the bare name reaches the caller's run, with one warning per request
    assert await _attach(ts, 'acme.docBrain', reader, 'task.data') is prompt
    assert len(warned) == 1 and 'acme.docBrain' in warned[0]

    # A failed read is not remembered: the next request reads the artifact again
    assert await _attach(ts, 'acme.docBrain', reader, 'task.data') is prompt
    assert len(reads) == 2

    # A start by the same name reads the publication and surfaces its artifact's error
    with pytest.raises(StorageError, match='sha256 mismatch'):
        await _resolve(ts, 'acme.docBrain', reader, 'task.data')


async def test_an_unreadable_later_publication_never_blocks_an_earlier_one(monkeypatch, catalog, engines, deployments):
    """The team's version 2 cannot be read and the caller runs it there: their personal version 1 ranks first and
    answers a read and a start; the team's error stands where the team rung does, so a team root still meets it.
    """
    from ai.account.store import StorageError

    deployments.deploy('=user/user-a', version=1)
    deployments.deploy('=team/team-1', version=2)
    ts = _server()
    _live_team_sources(ts, 'prompt_1')
    real = deployments.deployments_artifact

    async def deployments_artifact(org_id, project_id, version):
        # Only the team's version is broken
        if version == 2:
            raise StorageError(f'{project_id} v{version}: artifact sha256 mismatch - refusing to load')
        return await real(org_id, project_id, version)

    monkeypatch.setattr(deployments, 'deployments_artifact', deployments_artifact)

    resolution = await ts.resolve_target(_caller(), 'acme.docBrain', 'task.data', mode=RESOLVE_READ)
    assert resolution.control is None and resolution.pin.rung == 'me'
    control = await _resolve(ts, 'acme.docBrain', _caller(), 'task.data')
    assert control.rung == 'me' and control.version == 1

    for mode in (RESOLVE_READ, RESOLVE_START):
        with pytest.raises(StorageError, match='sha256 mismatch'):
            await ts.resolve_target(_caller(), '=team/team-1/acme.docBrain', 'task.data', mode=mode)


async def test_unreadable_publication_rows_leave_a_bare_attach_to_the_callers_one_live_run(
    monkeypatch, catalog, engines, deployments
):
    """The publish rows cannot be read: a stop, a monitor or a status by the bare name reaches the caller's one live
    personal run, no default being known; a read, a start and a call naming its version still meet the failure.
    """
    from ai.account.store import StorageError
    from ai.modules.task import task_server as task_server_module

    deployments.deploy('=user/user-a', version=1)
    ts = _server()
    mine = _control(ts, run_kind='deploy', owner_kind='user', source='prompt_1')
    mine.version = 1

    async def publish_of_app(org_id, kind, app_id):
        # The publication table is unreachable
        raise StorageError('publish rows unavailable')

    monkeypatch.setattr(deployments, 'publish_of_app', publish_of_app)
    warned = []
    monkeypatch.setattr(task_server_module, 'warning', lambda message: warned.append(message))

    # Every attach by the bare name answers the run (the failure is its answer when not)
    for require in ('task.monitor', 'task.control'):
        try:
            answer = await _attach(ts, 'acme.docBrain', _caller(), require)
        except StorageError as e:
            answer = e
        assert answer is mine, (require, answer)
    assert warned and all('acme.docBrain' in line for line in warned)

    # A read and a start rank publications, and a version names one: each surfaces the failed read
    for mode in (RESOLVE_READ, RESOLVE_START):
        with pytest.raises(StorageError, match='publish rows unavailable'):
            await ts.resolve_target(_caller(), 'acme.docBrain', 'task.data', mode=mode)
    with pytest.raises(StorageError, match='publish rows unavailable'):
        await _attach(ts, 'acme.docBrain:1', _caller(), 'task.data')


async def test_a_callers_own_run_of_another_source_keeps_an_attach_off_the_teams_unattended_run(
    catalog, engines, deployments
):
    """The caller runs only prompt_1 on the team; the team's scheduled webhook_1 run never answers their bare name."""
    deployments.deploy('=team/team-1', version=2)
    ts = _server()
    prompt = _live_team_sources(ts, 'prompt_1')['prompt_1']
    scheduled = _control(
        ts, run_kind='deploy', owner_kind='team', team_id='team-1', source='webhook_1', user_id='', caller_id=''
    )
    scheduled.version = 2
    controller = _team_reader(['task.data', 'task.control', 'task.monitor'])

    # No live run of the default under the caller's name: the refusal a missing run gets
    with pytest.raises(TaskError) as excinfo:
        await _attach(ts, 'acme.docBrain', controller)
    assert excinfo.value.code == TaskError.NOT_REGISTERED

    # The caller's own run is reached by its source's name
    assert await _attach(ts, 'acme.docBrain.prompt_1', controller) is prompt

    # A member with no run of their own on the rung still watches the team's unattended run
    watcher = _caller('user-b', teams=('team-1',))
    assert await _attach(ts, 'acme.docBrain', watcher) is scheduled


async def test_a_publications_default_is_read_from_its_artifact_once(monkeypatch, catalog, engines, deployments):
    """A version's artifact never changes: two bare-name calls read it once."""
    deployments.deploy('=team/team-1', version=2)
    ts = _server()
    live = _live_team_sources(ts, 'webhook_1', 'prompt_1')
    reads = _artifact_reads(monkeypatch, deployments)
    reader = _team_reader(['task.data'])

    for _ in range(2):
        assert await _attach(ts, 'acme.docBrain', reader, 'task.data') is live['webhook_1']
    assert reads == [('org-1', 'acme.docBrain', 2)]


@pytest.mark.parametrize(
    ('mode', 'pipeline', 'sources', 'code'),
    [
        (RESOLVE_START, _no_default, ('webhook_1', 'prompt_1'), TaskError.SOURCE_REQUIRED),
        (RESOLVE_ATTACH, None, ('prompt_1',), TaskError.NOT_REGISTERED),
    ],
    ids=['held-rung', 'attach-both-passes'],
)
async def test_one_request_reads_the_publications_once(
    monkeypatch, catalog, engines, deployments, mode, pipeline, sources, code
):
    """A held rung and an attach's two passes reuse the publications the default was read from."""
    from ai.modules.task import task_server as task_server_module

    deployments.deploy('=team/team-1', version=2, pipeline=pipeline() if pipeline else None)
    ts = _server()
    _live_team_sources(ts, *sources)
    calls = []
    real = task_server_module.resolve_pins

    async def resolve_pins(*args, **kwargs):
        # Every publish-row read of the request is counted
        calls.append(args[2])
        return await real(*args, **kwargs)

    monkeypatch.setattr(task_server_module, 'resolve_pins', resolve_pins)

    with pytest.raises(TaskError) as excinfo:
        await ts.resolve_target(_team_reader(['task.data']), 'acme.docBrain', 'task.data', mode=mode)
    assert excinfo.value.code == code
    assert calls == ['acme.docBrain']


# =============================================================================
# EVERY ACCESS REFUSAL OF THE RESOLVER CARRIES THE PERMISSION CODE
# =============================================================================


def _denied(excinfo) -> bool:
    """Whether a refusal is the coded permission refusal: still a PermissionError, with TASK_PERMISSION_DENIED."""
    return (
        isinstance(excinfo.value, PermissionError) and getattr(excinfo.value, 'code', None) == 'TASK_PERMISSION_DENIED'
    )


async def test_a_foreign_or_vanished_control_id_is_refused_with_the_permission_code():
    """The docs name it permission_denied: an id not yours and one that no longer exists read the same."""
    ts = _server()
    mine = _control(ts, run_kind='dev')
    for account, target in ((_account(user_id='user-b'), mine.control_id), (_account(), '=control/' + 'f' * 32)):
        with pytest.raises(PermissionError) as excinfo:
            await _attach(ts, target, account)
        assert _denied(excinfo) and 'not your control' in str(excinfo.value), target


async def test_a_team_root_the_caller_is_no_member_of_is_refused_with_the_permission_code():
    ts = _server()
    _control(ts, run_kind='deploy', owner_kind='team', team_id='team-2')
    for root in ('=team/team-2', '@Production'):
        with pytest.raises(PermissionError) as excinfo:
            await _attach(ts, f'{root}/acme.docBrain.parsePDF', _account())
        assert _denied(excinfo) and 'not a member' in str(excinfo.value), root


async def test_a_scoped_keys_other_team_root_is_refused_with_the_permission_code():
    ts = _server()
    own = _control(ts, run_kind='deploy', owner_kind='team', team_id='team-1')
    scoped = _account(endpoints=[own.address])
    for root in ('=team/team-2', '@Production'):
        with pytest.raises(PermissionError) as excinfo:
            await _attach(ts, f'{root}/{own.address}', scoped, 'task.data')
        assert _denied(excinfo) and 'frozen to its own team' in str(excinfo.value), root


async def test_another_orgs_root_is_refused_with_the_permission_code():
    with pytest.raises(PermissionError) as excinfo:
        await _attach(_server(), '=org/org-9/acme.docBrain.parsePDF', _account())
    assert _denied(excinfo) and 'active org' in str(excinfo.value)


async def test_an_address_outside_a_scoped_keys_endpoints_is_refused_with_the_permission_code():
    ts = _server()
    control = _control(ts, run_kind='deploy', owner_kind='team', team_id='team-1')
    with pytest.raises(PermissionError) as excinfo:
        await _attach(ts, control.address, _account(endpoints=['acme.other.webhook_1']), 'task.data')
    assert _denied(excinfo) and 'scoped to other endpoints' in str(excinfo.value)


async def test_a_control_without_the_permission_asked_is_refused_with_the_permission_code():
    """The run-scoped check every resolution runs: no permission on the run, or not the one the verb needs."""
    ts = _server()
    control = _control(ts, run_kind='deploy', owner_kind='team', team_id='team-1')
    with pytest.raises(PermissionError) as excinfo:
        ts._verify_control(control, _account(user_id='user-b', team_id='team-9'), 'task.data')
    assert _denied(excinfo) and 'no permissions for this task' in str(excinfo.value)
    reader = _team_reader(['task.data'])
    with pytest.raises(PermissionError) as excinfo:
        ts._verify_control(control, reader, 'task.control')
    assert _denied(excinfo) and "'task.control' denied" in str(excinfo.value)


async def test_a_version_pin_the_caller_may_not_reach_is_refused_with_the_permission_code(
    catalog, engines, deployments
):
    """A version that is not the published one needs task.control; the store serves only ready versions."""
    deployments.deploy('=team/team-1', version=2)
    deployments.publish(version=2)
    _rail(deployments, 1, 'private')
    ts = _server()
    with pytest.raises(PermissionError) as excinfo:
        await _resolve(ts, f'{ADDRESS}:1', _team_reader(['task.data']), 'task.data')
    assert _denied(excinfo) and 'task.control' in str(excinfo.value)
    stranger = _caller('user-z', dev_team='team-z', teams=('team-z',), org='org-2', developer_id='globex')
    with pytest.raises(PermissionError) as excinfo:
        await _resolve(ts, f'@public/{ADDRESS}:1', stranger, 'task.data')
    assert _denied(excinfo) and 'only ready versions' in str(excinfo.value)


async def test_a_team_publication_the_member_may_not_use_is_refused_with_the_permission_code(
    catalog, engines, deployments
):
    """A publication's start checks the team permission the request needs, as a live control's check does."""
    deployments.deploy('=team/team-1', version=2)
    with pytest.raises(PermissionError) as excinfo:
        await _resolve(_server(), f'=team/team-1/{ADDRESS}', _team_reader(['task.monitor']), 'task.data')
    assert _denied(excinfo) and "'task.data' denied for this task" in str(excinfo.value)


# =============================================================================
# A COPY WITHDRAWN UNDER A CALL: THE NAME GOES ON TO THE NEXT RUNG THAT SERVES
# =============================================================================

ME, TEAM, PUBLIC = '=user/user-a', '=team/team-1', '@public'
RUNG_OF = {ME: '@me', TEAM: '@team', PUBLIC: '@public'}


@pytest.fixture
def ticking(monkeypatch):
    """A monotonic clock that moves on every read, so no two steps of a call share an instant on any platform."""
    from ai.modules.task import task_control, task_engine, task_server
    from ai.modules.task.commands import engine_access

    clock = _Ticking()
    for module in (task_control, task_engine, task_server, engine_access):
        if hasattr(module, 'time'):
            monkeypatch.setattr(module, 'time', clock)


class _Ticking:
    """The ``time`` module with a ``monotonic`` of its own."""

    def __init__(self) -> None:
        self._now = 1000.0

    def __getattr__(self, name):
        return getattr(time, name)

    def monotonic(self) -> float:
        self._now += 0.001
        return self._now


class _Rungs:
    """What each rung publishes, changed the way the publisher's commands change it, and what the engines were sent."""

    def __init__(self, deployments) -> None:
        self.deployments = deployments
        self.ts = sharing._server()
        self.sent = []
        self.admitted = []

    def publish(self, audience, version=1, *, source=True, pipeline=None):
        """Publish ``version`` on ``audience``; with ``source=False`` it has no ``webhook_1``."""
        pipeline = pipeline or (_pipeline(instructions=[f'v{version}']) if source else _renamed_source(f'v{version}'))
        if audience == PUBLIC:
            self.deployments.publish(version=version)
            self.deployments.artifacts[('org-1', 'acme.docBrain', version)] = pipeline
        else:
            self.deployments.deploy(audience, version=version, pipeline=pipeline)

    def remove_row(self, audience):
        """The first step of an unpublish: the publication is gone, nobody has been told."""
        if audience == PUBLIC:
            self.deployments.publics.clear()
        else:
            self.deployments.deployments.pop(('org-1', audience, 'acme.docBrain'), None)

    async def unpublish(self, audience):
        """A whole unpublish: the publication goes, then its runs (``deploy_events.release_deployment_holds``)."""
        self.remove_row(audience)
        await self.release(audience)

    async def release(self, audience):
        """The second step: the runs of the publication end."""
        await self.ts.release_deployment_holds(DeploymentRef('org-1', audience, 'acme.docBrain'))

    def control(self, rung):
        """The caller's registered run on ``rung``, or None."""
        return next((c for c in self.ts._task_control.values() if c.rung == rung), None)

    def moves(self):
        """The server log's lines about a call that moved."""
        lines = [str(call.args[0]) for call in self.ts.debug_message.call_args_list]
        return [line for line in lines if line.startswith('Call to ')]


@pytest.fixture
def rungs(catalog, engines, deployments, ticking, monkeypatch):
    """The rungs of one pipe, and engines that answer a request by naming the instructions they were opened with."""
    from ai.modules.task.task_engine import TaskEngine

    world = _Rungs(deployments)

    async def send(self, request, **_):
        if not self.is_live:
            raise RuntimeError('Task is terminating, cannot process data requests')
        arguments = request['arguments']
        world.sent.append((self, arguments['subcommand'], arguments))
        if arguments['subcommand'] == 'open':
            return {'body': {'pipeId': len(world.sent), 'traceId': f'1.1.{len(world.sent)}'}}
        return {'body': {'answer': 'ok'}}

    admit = TaskEngine.admit_binding

    def admitted(self, *args, **kwargs):
        # Every admission is one request in the usage of the run it is made on
        world.admitted.append(self)
        return admit(self, *args, **kwargs)

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    monkeypatch.setattr(TaskEngine, 'admit_binding', admitted)
    return world


async def _call(world, door='submit', name=ADDRESS, account=None, **arguments):
    """One request by ``name`` through ``door``: a submit, or a data frame that starts a binding."""
    from .commands.test_cmd_submit import _conn

    # On the server each message runs in a task of its own, with a wait of its own (END_WAITED); a test's calls share one
    task_engine.END_WAITED.set(0.0)
    conn = _conn(world.ts, account or _caller())
    if door == 'submit':
        arguments = {'name': name, 'data': b'ping', **arguments}
        return (await conn.on_rrext_submit(conn.build_request('rrext_submit', arguments=arguments)))['body']
    frame = {'token': name, 'subcommand': door, 'object': {'name': 'x'}, 'mimeType': 'text/plain', **arguments}
    if door == 'process':
        frame['data'] = b'ping'
    return (await conn.on_rrext_process(conn.build_request('rrext_process', arguments=frame)))['body']


def _once(monkeypatch, owner, name, act, *, at=1):
    """Run ``act`` inside the ``at``-th call of ``owner.name``, after the original has answered."""
    real, count = getattr(owner, name), []

    async def wrapped(*args, **kwargs):
        answer = await real(*args, **kwargs)
        count.append(1)
        if len(count) == at:
            await act()
        return answer

    monkeypatch.setattr(owner, name, wrapped)


def _withdraw_at(monkeypatch, world, point, audience=ME):
    """
    Arm one unpublish of ``audience`` at a point of the next call.

    Args:
        point: ``looking`` (once the call has read the publications), ``starting`` (while the engine of the copy
            starts), ``moving`` (once the copy's run was found on an older version), ``waiting`` (while the
            request waits for a running engine).
    """
    from ai.modules.task import task_server as task_server_module
    from ai.modules.task.task_engine import TaskEngine

    async def unpublish():
        await world.unpublish(audience)

    async def unpublish_row():
        world.remove_row(audience)

    if point in ('looking', 'moving'):
        _once(monkeypatch, task_server_module, 'resolve_pins', unpublish if point == 'looking' else unpublish_row)
    elif point == 'waiting':
        _once(monkeypatch, TaskEngine, 'wait_for_running', unpublish)
    else:
        real, done = TaskEngine.start_task, []

        async def stopped_midway(self):
            if not done:
                done.append(1)
                await world.unpublish(audience)
                # What the engine raises when a stop comes before its process is up (TaskEngine.start_task)
                raise RuntimeError('the task was stopped before it started')
            await real(self)

        monkeypatch.setattr(TaskEngine, 'start_task', stopped_midway)


def _nothing_left(world):
    """No open request, hold or start lock without a registered run behind it."""
    controls = list(world.ts._task_control.values())
    assert [c for c in controls if c.inflight] == []
    held = {key for engine in world.ts._engines.values() for key in engine.holds}
    assert held == {c.key for c in controls if c.task is not None and c.task.is_live}
    assert [engine for engine in world.ts._engines.values() if not engine.holds] == []
    assert world.ts._engines.starting == frozenset() and not world.ts._engines._control_starts


@pytest.mark.parametrize('door', ['submit', 'open', 'process', 'tool'])
@pytest.mark.parametrize('point', ['looking', 'starting', 'moving', 'waiting'])
async def test_a_call_whose_copy_is_withdrawn_is_answered_by_the_next_rung(rungs, monkeypatch, point, door):
    """D1, D6, D8, D9, D13. Before: TASK_ENGINE_UNAVAILABLE or TASK_STOPPED, though the team served throughout."""
    rungs.publish(ME)
    rungs.publish(TEAM, 7)
    if point == 'moving':
        # The caller's @me run is on version 1 when version 2 is published
        assert (await _call(rungs))['resolved'] == '@me'
        rungs.publish(ME, 2)
        rungs.sent.clear()
        rungs.admitted.clear()
    _withdraw_at(monkeypatch, rungs, point)
    if point == 'moving':
        # Its runs end only once the call has read the rungs again
        from ai.modules.task import task_server as task_server_module

        _once(monkeypatch, task_server_module, 'resolve_pins', lambda: rungs.release(ME), at=3)

    body = await _call(rungs, door)

    team = rungs.control('team')
    assert team is not None and team.version == 7 and rungs.control('me') is None
    if door == 'submit':
        assert (body['resolved'], body['team'], body['version']) == ('@team', 'team-1', 7)
        assert (body['token'], body['converged']) == (team.control_id, 'started')
        assert body['engineKey'] == team.task.engine_key
    elif door != 'tool':
        assert (body['controlId'], body['address']) == (team.control_id, ADDRESS)
    assert [sent[0] for sent in rungs.sent] == rungs.admitted == [team.task]
    assert team.stats.failedCount == 0 and (door == 'tool' or team.stats.totalCount == 1)
    assert [line.split(':')[0] for line in rungs.moves()] == [
        f'Call to "{ADDRESS}" moved from @me v{2 if point == "moving" else 1} to @team team-1 v7'
    ]
    _nothing_left(rungs)


async def test_a_published_version_without_the_source_gives_way_to_the_next_rung(rungs):
    """D1, D9, D11. Before: not running, whatever the team and the store served, for as long as the @me run lived."""
    rungs.publish(ME)
    rungs.publish(TEAM, 7, source=False)
    rungs.publish(PUBLIC, 9)
    assert (await _call(rungs))['resolved'] == '@me'
    mine = rungs.control('me')
    mine.begin_request()
    rungs.publish(ME, 2, source=False)

    read = await rungs.ts.resolve_target(_caller(), ADDRESS, 'task.data', mode=RESOLVE_READ)
    assert (read.control, read.pin.rung, read.pin.version) == (None, 'public', 9)
    body = await _call(rungs)
    assert (body['resolved'], body['version'], body['converged']) == ('@public', 9, 'started')
    assert rungs.moves() == [f'Call to "{ADDRESS}" moved from @me v2 to @public v9: it has no source "webhook_1"']

    # The run passed over goes on for the request open on it
    assert mine.live and mine.version == 1 and rungs.ts._task_control.get(mine.key) is mine
    mine.end_request()
    _nothing_left(rungs)


async def test_the_order_starts_at_me_again_on_every_look(rungs, monkeypatch):
    """D2, D3. The team's copy is withdrawn while @me is published: the second look answers from @me."""
    rungs.publish(TEAM, 7)
    rungs.publish(PUBLIC, 9)

    async def swap():
        rungs.publish(ME, 3)
        await rungs.unpublish(TEAM)

    from ai.modules.task.task_engine import TaskEngine

    _once(monkeypatch, TaskEngine, 'wait_for_running', swap)
    body = await _call(rungs)
    assert (body['resolved'], body['version']) == ('@me', 3) and rungs.control('team') is None


#: How a call whose run ended under it is refused, before and after: by where it was when the run ended
_RUN_ENDED = (TaskError.ENGINE_UNAVAILABLE, TaskError.STOPPED, TaskError.NOT_REGISTERED)


@pytest.mark.parametrize('live', [False, True])
async def test_a_call_that_names_a_place_a_version_or_a_run_never_moves(rungs, monkeypatch, live):
    """D4. Only a bare name means the first rung that serves, whether or not the run named is up already."""
    from ai.modules.task.task_engine import TaskEngine

    # The very version the call names: the team's would do for it, if a call by version could move
    rungs.publish(TEAM, 1)
    real = TaskEngine.wait_for_running
    for name in (f'@me/{ADDRESS}', f'{ADDRESS}:1', f'@me/{ADDRESS}:1', None):
        for door in ('submit', 'open', 'process', 'tool'):
            monkeypatch.setattr(TaskEngine, 'wait_for_running', real)
            rungs.publish(ME)
            if name is None or live:
                # A run id: a submit takes it as its name, an open in its token slot
                await _call(rungs, name=name or f'@me/{ADDRESS}')
            rungs.sent.clear()
            _withdraw_at(monkeypatch, rungs, 'waiting')
            with pytest.raises(RuntimeError) as refused:
                await _call(rungs, door, name or rungs.control('me').control_id)
            # An open by run id finds out on the engine itself, whose refusal is a bare RuntimeError
            assert getattr(refused.value, 'code', TaskError.STOPPED) in _RUN_ENDED, (name, door)
            assert rungs.control('team') is None and rungs.sent == [] and rungs.moves() == [], (name, door)


async def test_every_other_refusal_still_ends_the_call(rungs, monkeypatch):
    """D5. Credit, payment, an operator's stop and a deleted org are answers, even while the team serves."""
    import ai.account

    from ai.account.base import OutOfCreditsError, SubscriptionRequiredError
    from ai.modules.task import store_gate
    from ai.modules.task.task_engine import TaskEngine

    rungs.publish(ME)
    rungs.publish(TEAM, 7)

    def _refused_alone(expected, told):
        assert isinstance(told.value, expected)
        assert rungs.control('team') is None and rungs.sent == [] and rungs.moves() == []

    async def withdrawn_then(error, *_):
        # Even with the copy withdrawn at that very moment, the refusal is about the caller
        await rungs.unpublish(ME)
        rungs.publish(ME)
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(ai.account.account, 'check_spend', AsyncMock(return_value='broke'), raising=False)
        with pytest.raises(OutOfCreditsError) as told:
            await _call(rungs, 'open')
        _refused_alone(OutOfCreditsError, told)
    await rungs.unpublish(ME)
    rungs.publish(ME)
    with monkeypatch.context() as patch:
        error = SubscriptionRequiredError('subscribe')
        patch.setattr(store_gate, 'subscription_refusal', lambda *a, **k: withdrawn_then(error))
        with pytest.raises(SubscriptionRequiredError) as told:
            await _call(rungs)
        _refused_alone(SubscriptionRequiredError, told)

    async def operator_stop():
        await rungs.ts.stop_engine(rungs.control('me').task.engine_key, 'maintenance')

    with monkeypatch.context() as patch:
        _once(patch, TaskEngine, 'wait_for_running', operator_stop)
        with pytest.raises(RuntimeError, match='terminating') as told:
            await _call(rungs)
        _refused_alone(RuntimeError, told)

    await _call(rungs)
    rungs.sent.clear()
    mine = rungs.control('me')
    rungs.ts._scope_revoked = {scope: mine.registered_at + 1 for scope in _scopes(mine)}
    with pytest.raises(TaskError) as told:
        await _call(rungs)
    _refused_alone(TaskError, told)
    assert told.value.reason == 'deleted'


@pytest.mark.parametrize('named', [ADDRESS, 'acme.docBrain'], ids=['a source', 'the bare name'])
@pytest.mark.parametrize(('withdrawn', 'serves'), [(ME, TEAM), (TEAM, PUBLIC)], ids=['me', 'team'])
async def test_a_read_passes_over_a_withdrawn_run_to_the_run_a_start_would_use(rungs, named, withdrawn, serves):
    """The first rung's run is withdrawn and still registered: the caller's run on the next one is read, not its publication."""
    rungs.publish(serves)
    await _call(rungs)
    next_run = rungs.control(RUNG_OF[serves][1:])
    rungs.publish(withdrawn)
    await _call(rungs)
    gone = rungs.control(RUNG_OF[withdrawn][1:])
    rungs.remove_row(withdrawn)
    rungs.ts._deployment_revoked[gone.deployment] = task_server.time.monotonic()

    read = await rungs.ts.resolve_target(_caller(), named, 'task.data', mode=RESOLVE_READ)

    assert read.control is next_run and read.pin is None
    # A read ends nothing, and the next call is answered by the run it described
    assert rungs.control(gone.rung) is gone
    rungs.sent.clear()
    await _call(rungs, name=named)
    assert [engine for engine, _, _ in rungs.sent] == [next_run.task] and rungs.control(gone.rung) is None


async def test_a_read_is_not_made_ambiguous_by_a_withdrawn_run(catalog, engines, deployments):
    """Unpublished and published again: the old run is on its way out, so the new one is the version's one live source."""
    deployments.deploy('=team/team-1', version=2, pipeline=_no_default())
    ts = _server()
    live = _live_team_sources(ts, 'webhook_1', 'prompt_1')
    reader = _team_reader(['task.data'])
    assert await _answer(ts, 'acme.docBrain', reader, RESOLVE_READ) == TaskError.SOURCE_REQUIRED

    old, new = live['prompt_1'], live['webhook_1']
    old.deployment = new.deployment = DeploymentRef('org-1', '=team/team-1', 'acme.docBrain')
    ts._deployment_revoked[old.deployment] = withdrawn = time.monotonic()
    old.registered_at, new.registered_at = withdrawn - 1, withdrawn + 1

    assert await _answer(ts, 'acme.docBrain', reader, RESOLVE_READ) is new

    # Nor when a run of another version makes the walk look again among the published one's
    _live_team_sources(ts, 'prompt_2', version=1)['prompt_2'].registered_at = withdrawn + 1
    assert await _answer(ts, 'acme.docBrain', reader, RESOLVE_READ) is new


def _scopes(control):
    """The team and org a run belongs to, as the deletion of one names them."""
    from ai.modules.task.task_server import control_scopes

    return list(control_scopes(control))


#: One node more than ``_pipeline``: a version with it runs on another engine
_PROMPT_2 = {
    'id': 'prompt_2',
    'provider': 'rocketride.prompt',
    'config': {},
    'input': [{'lane': 'questions', 'from': 'webhook_1'}],
}


@pytest.mark.parametrize('name', [ADDRESS, f'@me/{ADDRESS}'])
@pytest.mark.parametrize('door', ['submit', 'open', 'process', 'tool'])
async def test_a_call_waiting_on_a_run_another_call_moves_is_answered(rungs, monkeypatch, door, name):
    """
    D1, D2, D4. The run goes to version 2 on another engine while a call waits for the first engine.

    A bare name finds the run again, on its new engine. A data frame that names its rung was admitted before the
    wait and finishes on the first engine, and such a submit is told to send again: both as before.
    """
    from ai.modules.task.task_engine import TaskEngine

    rungs.publish(ME)
    await _call(rungs)
    mine = rungs.control('me')
    first = mine.task
    rungs.sent.clear()
    rungs.admitted.clear()

    async def moved_by_another_call():
        rungs.publish(ME, 2, pipeline=_pipeline(extra=_PROMPT_2))
        await rungs.ts.resolve_target(_caller(), ADDRESS, 'task.data')
        assert mine.version == 2 and mine.moved

    _once(monkeypatch, TaskEngine, 'wait_for_running', moved_by_another_call)
    if name != ADDRESS and door == 'submit':
        with pytest.raises(TaskError, match='send the request again'):
            await _call(rungs, door, name)
        assert rungs.sent == [] and rungs.moves() == []
        return
    body = await _call(rungs, door, name)
    answered = mine.task if name == ADDRESS else first
    assert [sent[0] for sent in rungs.sent] == rungs.admitted == [answered]
    if name == ADDRESS:
        assert answered is not first and rungs.control('me') is mine
        assert door != 'submit' or (body['resolved'], body['version']) == ('@me', 2)
        assert rungs.moves() == [f'Call to "{ADDRESS}" moved from @me v1 to @me v2: its run was moved or restarted']
    else:
        assert rungs.moves() == []


@pytest.mark.parametrize('restarted', [False, True])
@pytest.mark.parametrize('door', ['submit', 'open', 'process', 'tool'])
async def test_a_call_waiting_on_a_run_that_moves_away_and_back_is_answered(rungs, monkeypatch, door, restarted):
    """D1. The run is on the key and version the call found, its engine started again or not; the engine found is gone."""
    from ai.modules.task.task_engine import TaskEngine

    rungs.publish(ME)
    await _call(rungs)
    first = rungs.control('me').task
    rungs.sent.clear()

    async def moved_away_and_back():
        rungs.publish(ME, 2, pipeline=_pipeline(extra=_PROMPT_2))
        await rungs.ts.resolve_target(_caller(), ADDRESS, 'task.data')
        rungs.publish(ME, 1)
        mine = (await rungs.ts.resolve_target(_caller(), ADDRESS, 'task.data')).control
        if restarted:
            await rungs.ts.ensure_engine(mine)

    _once(monkeypatch, TaskEngine, 'wait_for_running', moved_away_and_back)
    await _call(rungs, door)
    (sent,) = rungs.sent
    assert sent[0] is rungs.control('me').task and sent[0] is not first
    _nothing_left(rungs)


@pytest.mark.parametrize('door', ['submit', 'open', 'process', 'tool'])
async def test_the_version_that_answers_is_the_version_that_was_checked(rungs, monkeypatch, door):
    """D5. The run goes to version 2 on the same engine while a call waits; version 2 is refused to the caller."""
    from ai.account.base import SubscriptionRequiredError
    from ai.modules.task import store_gate
    from ai.modules.task.task_engine import TaskEngine

    rungs.publish(ME)
    await _call(rungs)
    mine = rungs.control('me')
    first = mine.task
    rungs.sent.clear()

    async def version_2_is_paid(control, account):
        if control.version == 2:
            raise SubscriptionRequiredError('subscribe')

    async def moved_on_the_same_engine():
        rungs.publish(ME, 2)
        await rungs.ts.resolve_target(_caller(), ADDRESS, 'task.data')
        assert mine.version == 2 and mine.task is first and not mine.moved
        monkeypatch.setattr(store_gate, 'require_access', version_2_is_paid)

    _once(monkeypatch, TaskEngine, 'wait_for_running', moved_on_the_same_engine)
    with pytest.raises(SubscriptionRequiredError):
        await _call(rungs, door)
    assert rungs.sent == []
    _nothing_left(rungs)


@pytest.mark.parametrize('name', [f'{ADDRESS}:1', f'@me/{ADDRESS}:1'])
@pytest.mark.parametrize('door', ['submit', 'open', 'process', 'tool'])
async def test_a_call_that_names_a_version_is_not_run_on_the_one_its_run_moves_to(rungs, monkeypatch, door, name):
    """D4. ``:1`` finds the run of version 1; a newer version goes on that run, on its engine, before the admission."""
    from ai.modules.task.commands.cmd_data import DataCommands
    from ai.modules.task.task_engine import TaskEngine

    rungs.publish(ME)
    await _call(rungs)
    mine = rungs.control('me')
    first = mine.task
    rungs.sent.clear()
    rungs.admitted.clear()

    async def moved_on_the_same_engine():
        rungs.publish(ME, 2)
        await rungs.ts.resolve_target(_caller(), ADDRESS, 'task.data')
        assert mine.version == 2 and mine.task is first and not mine.moved

    # The last wait before the admission: for the engine in a submit, for the credit in a data frame
    wait = (TaskEngine, 'wait_for_running') if door == 'submit' else (DataCommands, '_require_credit')
    _once(monkeypatch, *wait, moved_on_the_same_engine)
    with pytest.raises(TaskError, match='send the request again') as refused:
        await _call(rungs, door, name)
    assert refused.value.code == TaskError.ENGINE_UNAVAILABLE
    assert rungs.sent == rungs.admitted == []
    _nothing_left(rungs)

    # Sent again it is served version 1, by a run of its own
    await _call(rungs, door, name)
    [(_, _, arguments)] = rungs.sent
    assert "'v1'" in repr(arguments) and "'v2'" not in repr(arguments)


@pytest.mark.parametrize('name', [f'{ADDRESS}:1', f'@me/{ADDRESS}:1'])
@pytest.mark.parametrize('door', ['submit', 'open', 'process', 'tool'])
async def test_a_call_that_names_a_version_is_not_refused_by_the_rules_of_another(rungs, monkeypatch, door, name):
    """D4. ``:1`` finds the run of version 1; version 2 goes on that run, and what is checked next is version 2's."""
    from ai.modules.task.commands.cmd_data import DataCommands
    from ai.modules.task.task_engine import TaskEngine

    rungs.publish(ME)
    await _call(rungs)
    rungs.sent.clear()

    async def moved():
        rungs.publish(ME, 2)
        await rungs.ts.resolve_target(_caller(), ADDRESS, 'task.data')
        assert rungs.control('me').version == 2
        raise refusal

    # A parameter version 2 lacks, a payment it asks, a spec it may not run
    for refusal in (TaskError(TaskError.PARAM_REJECTED, 'v2'), PermissionError('v2'), ValueError('v2')):
        rungs.publish(ME)
        await _call(rungs)
        rungs.sent.clear()
        wait = (TaskEngine, 'wait_for_running') if door == 'submit' else (DataCommands, '_require_credit')
        with monkeypatch.context() as patched:
            _once(patched, *wait, moved)
            with pytest.raises(TaskError, match='send the request again') as refused:
                await _call(rungs, door, name)
        assert refused.value.code == TaskError.ENGINE_UNAVAILABLE and rungs.sent == []
    _nothing_left(rungs)


@pytest.mark.parametrize('door', ['submit', 'open'])
async def test_a_call_of_a_session_replaced_meanwhile_is_told_so_when_its_run_moved_too(rungs, monkeypatch, door):
    """The connection logs in anew in the same wait as the run of version 1 moves: the session is what it is told."""
    from ai.modules.task.commands.cmd_data import DataCommands
    from ai.modules.task.task_engine import TaskEngine

    from .commands.test_cmd_submit import _conn

    rungs.publish(ME)
    await _call(rungs)
    rungs.sent.clear()
    conn = _conn(rungs.ts, _caller())
    conn._session_epoch = 1

    async def logged_in_anew():
        rungs.publish(ME, 2)
        await rungs.ts.resolve_target(_caller(), ADDRESS, 'task.data')
        conn._session_epoch = 2

    wait = (TaskEngine, 'wait_for_running') if door == 'submit' else (DataCommands, '_require_credit')
    _once(monkeypatch, *wait, logged_in_anew)
    with pytest.raises(SessionChanged):
        if door == 'submit':
            arguments = {'name': f'{ADDRESS}:1', 'data': b'ping'}
            await conn.on_rrext_submit(conn.build_request('rrext_submit', arguments=arguments))
        else:
            frame = {'token': f'{ADDRESS}:1', 'subcommand': door, 'object': {'name': 'x'}, 'mimeType': 'text/plain'}
            await conn.on_rrext_process(conn.build_request('rrext_process', arguments=frame))
    assert rungs.sent == []
    _nothing_left(rungs)


async def test_a_call_of_a_replaced_session_does_not_look_again(rungs, monkeypatch):
    """The copy is withdrawn while its engine starts, and the connection logs in anew: no other rung is started."""
    from .commands.test_cmd_submit import _conn

    rungs.publish(ME)
    rungs.publish(TEAM, 7)
    conn = _conn(rungs.ts, _caller())
    conn._session_epoch = 1
    unpublish = rungs.unpublish

    async def logged_in_anew(audience):
        await unpublish(audience)
        conn._session_epoch = 2

    monkeypatch.setattr(rungs, 'unpublish', logged_in_anew)
    _withdraw_at(monkeypatch, rungs, 'starting')
    with pytest.raises(SessionChanged):
        arguments = {'name': ADDRESS, 'data': b'ping'}
        await conn.on_rrext_submit(conn.build_request('rrext_submit', arguments=arguments))
    assert rungs.control('team') is None and rungs.sent == []
    _nothing_left(rungs)


async def test_a_streamed_submit_is_told_the_run_that_serves_it_now(rungs, monkeypatch):
    """D1. The reply is the id the SDK opens on next: the run it names must not have ended during the last check."""
    from ai.modules.task import store_gate

    rungs.publish(ME)
    rungs.publish(TEAM, 7)
    await _call(rungs)
    _once(monkeypatch, store_gate, 'require_access', lambda: rungs.unpublish(ME))
    body = await _call(rungs, data=None)
    assert (body['resolved'], body['version']) == ('@team', 7)
    assert body['token'] == rungs.control('team').control_id
    _nothing_left(rungs)


@pytest.mark.parametrize('name', [f'{ADDRESS}:1', f'@me/{ADDRESS}:1'])
async def test_a_streamed_submit_is_not_told_a_run_of_another_version(rungs, monkeypatch, name):
    """D4. ``:1`` finds the run of version 1, and a newer version goes on that run during the last check."""
    from ai.modules.task import store_gate

    rungs.publish(ME)
    await _call(rungs)

    async def moved():
        rungs.publish(ME, 2)
        await rungs.ts.resolve_target(_caller(), ADDRESS, 'task.data')
        assert rungs.control('me').version == 2

    _once(monkeypatch, store_gate, 'require_access', moved)
    with pytest.raises(TaskError, match='send the request again'):
        await _call(rungs, name=name, data=None)
    assert (await _call(rungs, name=name, data=None))['version'] == 1
    _nothing_left(rungs)


async def _told_then(rungs, name=f'{ADDRESS}:1'):
    """A submit by ``name`` that streams its data: the run's id and version, and how that run goes on to version 2."""
    rungs.publish(ME)
    body = await _call(rungs, name=name, data=None)
    rungs.sent.clear()

    async def moved():
        rungs.publish(ME, 2)
        await rungs.ts.resolve_target(_caller(), ADDRESS, 'task.data')
        assert rungs.control('me').version == 2

    return body['token'], body['version'], moved


@pytest.mark.parametrize('door', ['open', 'process', 'tool'])
@pytest.mark.parametrize('wait', [None, 'store_gate.require_access', 'engine_for', 'DataCommands._require_credit'])
async def test_the_data_of_a_streamed_submit_is_not_sent_to_another_version(rungs, monkeypatch, wait, door):
    """D4. The run of ``:1`` goes on to version 2 after the submit's answer: before the open, or at a wait of it."""
    from ai.modules.task.commands import cmd_data

    token, version, moved = await _told_then(rungs)
    if wait is None:
        await moved()
    else:
        *owner, waited = wait.split('.')
        _once(monkeypatch, getattr(cmd_data, owner[0]) if owner else cmd_data, waited, moved)
    with pytest.raises(TaskError, match='send the request again') as refused:
        await _call(rungs, door, token, version=version)
    assert refused.value.code == TaskError.ENGINE_UNAVAILABLE and rungs.sent == []
    _nothing_left(rungs)
    # Sent again, it has a run of version 1
    again = await _call(rungs, name=f'{ADDRESS}:1', data=None)
    await _call(rungs, 'open', again['token'], version=again['version'])
    assert "'v1'" in repr(rungs.sent[-1][2]) and 'version' not in rungs.sent[-1][2]


async def test_the_data_of_a_streamed_submit_is_not_refused_by_another_versions_rules(rungs, monkeypatch):
    """D4. Version 2 asks what version 1 does not, and the run goes on to it while the open is checked."""
    from ai.modules.task.commands.cmd_data import DataCommands

    for refusal in (TaskError(TaskError.PARAM_REJECTED, 'v2'), PermissionError('v2'), SessionChanged('session')):
        token, version, moved = await _told_then(rungs)

        async def moved_and_refused(moved=moved, refusal=refusal):
            await moved()
            raise refusal

        with monkeypatch.context() as patched:
            _once(patched, DataCommands, '_require_credit', moved_and_refused)
            session = isinstance(refusal, SessionChanged)
            with pytest.raises(SessionChanged if session else TaskError) as refused:
                await _call(rungs, 'open', token, version=version)
        assert session or refused.value.code == TaskError.ENGINE_UNAVAILABLE
        assert rungs.sent == []

    # On its own version, its own refusal
    token, version, _ = await _told_then(rungs)
    with pytest.raises(TaskError) as refused:
        await _call(rungs, 'open', token, version=version, params={'nope': 1})
    assert refused.value.code == TaskError.PARAM_REJECTED
    _nothing_left(rungs)


async def test_a_run_on_another_version_is_not_prepared_for_the_data_of_a_streamed_submit(rungs, monkeypatch):
    """D4. The run went on to version 2 before the open came: its access is not asked, and its engine not started."""
    from ai.modules.task.commands.cmd_data import DataCommands

    token, version, moved = await _told_then(rungs)
    await moved()
    prepared = []

    async def noted(self, control, *_):
        prepared.append(control.version)
        raise AssertionError('prepared for a request that is refused')

    monkeypatch.setattr(DataCommands, '_new_binding', noted)
    with pytest.raises(TaskError, match='send the request again'):
        await _call(rungs, 'open', token, version=version)
    assert prepared == []


@pytest.mark.parametrize(
    ('door', 'wait'),
    # A submit asks for the access before it has the run
    [('submit', 'settle_drains')]
    + [(door, wait) for door in ('open', 'process', 'tool', 'id') for wait in ('require_access', 'settle_drains')],
)
@pytest.mark.parametrize('versioned', [True, False])
async def test_no_engine_of_another_version_is_started_for_a_call_that_names_one(
    rungs, monkeypatch, versioned, door, wait
):
    """D4. The engine of the run of ``:1`` stopped, and version 2 goes on the run before the call starts it again."""
    from ai.modules.task import store_gate, task_server
    from ai.modules.task.types import EngineState

    rungs.publish(ME)
    await _call(rungs)
    mine = rungs.control('me')
    mine.task.state, mine.task.dormant_reason = EngineState.STOPPED, 'ttl'
    rungs.ts._drop_engine(mine.task)
    rungs.sent.clear()
    started, build = [], rungs.ts._new_engine

    def built(control, shape):
        started.append(control.version)
        return build(control, shape)

    async def moved():
        rungs.publish(ME, 2)
        await rungs.ts.resolve_target(_caller(), ADDRESS, 'task.data')
        assert mine.version == 2 and started == []

    monkeypatch.setattr(rungs.ts, '_new_engine', built)
    _once(monkeypatch, store_gate if wait == 'require_access' else task_server.TaskServer, wait, moved)
    if door == 'id':
        door, name, extra = 'open', mine.control_id, {'version': 1} if versioned else {}
    else:
        name, extra = f'{ADDRESS}:1' if versioned else ADDRESS, {}
    if versioned:
        with pytest.raises(TaskError, match='send the request again') as refused:
            await _call(rungs, door, name, **extra)
        assert refused.value.code == TaskError.ENGINE_UNAVAILABLE
        assert (started, rungs.sent) == ([], [])
    else:
        # A call that gives no version starts the engine of the version the run is on
        await _call(rungs, door, name, **extra)
        assert started == [2] and "'v2'" in repr(rungs.sent[-1][2])
    _nothing_left(rungs)


async def test_an_open_that_gives_no_version_is_answered_by_the_run_as_it_is(rungs):
    """An older SDK, or a submit by a name that gives no version: the run's id is all the open names."""
    token, _, moved = await _told_then(rungs, ADDRESS)
    await moved()
    assert (await _call(rungs, 'open', token))['controlId'] == token
    [(_, _, arguments)] = rungs.sent
    assert "'v2'" in repr(arguments)


@pytest.mark.parametrize('version', [0, -1, True, '1', 1.0])
async def test_an_open_with_a_version_that_is_none_is_refused(rungs, version):
    """``version`` is a registry version, and goes with a run's id only: an address gives its own."""
    token, served, _ = await _told_then(rungs)
    for name, value in ((token, version), (ADDRESS, served)):
        with pytest.raises(TaskError) as refused:
            await _call(rungs, 'open', name, version=value)
        assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'version')
    assert rungs.sent == []
    _nothing_left(rungs)


@pytest.mark.parametrize('door', ['submit', 'open', 'process', 'tool'])
async def test_a_withdrawn_run_that_has_yet_to_end_is_not_sent_a_call(rungs, monkeypatch, door):
    """D1. An unpublish ends its runs one by one: this call's run is still registered when the request is admitted."""
    from ai.modules.task.task_engine import TaskEngine

    rungs.publish(ME)
    rungs.publish(TEAM, 7)
    await _call(rungs)
    mine = rungs.control('me')
    rungs.sent.clear()
    ends, remove, unpublishes = asyncio.Event(), rungs.ts.remove_task, []

    async def ends_later(key, **kwargs):
        await ends.wait()
        return await remove(key, **kwargs)

    async def unpublish_begins():
        unpublishes.append(asyncio.ensure_future(rungs.unpublish(ME)))
        while not rungs.ts._is_withdrawn(mine):
            await asyncio.sleep(0)
        assert rungs.ts._task_control.get(mine.key) is mine

    monkeypatch.setattr(rungs.ts, 'remove_task', ends_later)
    _once(monkeypatch, TaskEngine, 'wait_for_running', unpublish_begins)
    body = await _call(rungs, door)
    ends.set()
    await asyncio.gather(*unpublishes)
    # Besides the request, the engine is told to end what it kept for the withdrawn run
    asked = [repr(arguments) for _, subcommand, arguments in rungs.sent if subcommand in ('open', 'process', 'tool')]
    assert len(asked) == 1 and "'v7'" in asked[0] and "'v1'" not in asked[0]
    assert door != 'submit' or (body['resolved'], body['version']) == ('@team', 7)
    _nothing_left(rungs)


async def test_a_call_that_meets_a_run_already_ended_leaves_later_subscriptions_alone(rungs):
    """D9. A client that subscribes after the end waits for the address's next run (``remove_task``)."""
    rungs.publish(ME)
    await _call(rungs)
    mine = rungs.control('me')
    await rungs.unpublish(ME)
    forgotten = []
    rungs.ts._forget_control = lambda *a, **k: forgotten.append(a)
    with pytest.raises(TaskError) as refused:
        rungs.ts._check_engine_available(mine)
    assert refused.value.reason == 'unpublished' and forgotten == []


async def test_a_refusal_stands_when_the_store_cannot_say_whether_the_rung_still_serves(rungs, monkeypatch):
    """D5. A run that drives itself keeps its version; the read that looks for a withdrawal fails."""
    from ai.account.store import StorageError
    from ai.modules.task import task_server as task_server_module

    rungs.publish(ME)
    await _call(rungs)
    rungs.publish(ME, 2)
    monkeypatch.setattr(task_server_module.TaskServer, '_drives_itself', staticmethod(lambda *a, **k: True))
    real, reads = task_server_module.resolve_pins, []

    async def failing_after_the_first(*args, **kwargs):
        reads.append(1)
        if len(reads) > 1:
            raise StorageError('hiccup')
        return await real(*args, **kwargs)

    monkeypatch.setattr(task_server_module, 'resolve_pins', failing_after_the_first)
    with pytest.raises(TaskError) as refused:
        await _call(rungs, 'tool')
    assert (refused.value.code, refused.value.reason) == (TaskError.ENGINE_UNAVAILABLE, 'superseded')


async def test_a_call_that_leaves_two_copies_logs_both_moves_in_turn(rungs, monkeypatch):
    """D13. @me's version has no such source, and the team's copy is withdrawn while it starts."""
    rungs.publish(ME)
    rungs.publish(TEAM, 7, pipeline=_pipeline(extra=_PROMPT_2))
    rungs.publish(PUBLIC, 9)
    await _call(rungs)
    rungs.publish(ME, 2, source=False)
    _withdraw_at(monkeypatch, rungs, 'starting', TEAM)
    assert (await _call(rungs))['resolved'] == '@public'
    assert [line.split('" moved ')[1].split(':')[0] for line in rungs.moves()] == [
        'from @me v2 to @team team-1 v7',
        'from @me v2 to @public v9',
        'from @team team-1 v7 to @public v9',
    ]


async def test_the_params_go_to_the_copy_that_answers_and_are_checked_there(rungs, monkeypatch):
    """D6. One request, sent once: the second copy gets the caller's params, and its own map decides them."""
    exposing = {'parameters': {'tone': 'prompt_1.instructions'}}
    for door in ('submit', 'open', 'process'):
        for team_map, accepted in ((exposing, True), ({}, False)):
            with monkeypatch.context() as patch:
                rungs.sent.clear()
                rungs.publish(ME, pipeline={**_pipeline(), **exposing})
                rungs.publish(TEAM, 7, pipeline={**_pipeline(), **team_map})
                _withdraw_at(patch, rungs, 'waiting')
                if accepted:
                    await _call(rungs, door, params={'tone': ['Be brief.']})
                    (sent,) = rungs.sent
                    assert list(sent[2]['_caller']['params'].values()) == [{'instructions': ['Be brief.']}], door
                    assert 'params' not in sent[2]
                else:
                    with pytest.raises(TaskError) as refused:
                        await _call(rungs, door, params={'tone': ['Be brief.']})
                    assert refused.value.code == TaskError.PARAM_REJECTED and rungs.sent == [], door
                await rungs.unpublish(TEAM)


async def test_a_call_looks_five_times_and_then_gives_the_last_refusal(rungs, monkeypatch):
    """D7. A publisher that publishes and unpublishes under every look ends the call, not the server."""
    from ai.modules.task.task_engine import TaskEngine

    rungs.publish(ME)
    looks = []
    resolve = rungs.ts.resolve_target

    async def counted(*args, **kwargs):
        looks.append(1)
        return await resolve(*args, **kwargs)

    async def flap(self, **_):
        await rungs.unpublish(ME)
        rungs.publish(ME)

    rungs.ts.resolve_target = counted
    monkeypatch.setattr(TaskEngine, 'wait_for_running', flap)
    with pytest.raises(TaskError) as refused:
        await _call(rungs)
    assert refused.value.code in _RUN_ENDED and len(looks) == 5 and rungs.sent == []
    _nothing_left(rungs)


async def test_a_call_no_rung_can_answer_names_every_rung_it_tried(rungs, monkeypatch):
    """D1. The copy is withdrawn and nothing else serves; and the @me run whose version lost the source, alone."""
    rungs.publish(ME)
    _withdraw_at(monkeypatch, rungs, 'waiting')
    with pytest.raises(TaskError) as refused:
        await _call(rungs)
    every = ['@spec', '@me', '@team', '@org', '@public']
    assert (refused.value.code, refused.value.rungsTried) == (TaskError.NOT_REGISTERED, every)

    rungs.publish(ME)
    await _call(rungs)
    rungs.publish(ME, 2, source=False)
    for name, tried in ((ADDRESS, every), (f'@me/{ADDRESS}', ['@me'])):
        with pytest.raises(TaskError) as refused:
            await _call(rungs, name=name)
        assert (refused.value.code, refused.value.rungsTried) == (TaskError.NOT_REGISTERED, tried)


async def test_finding_a_run_by_name_does_not_move(rungs):
    """D10. An attach answers with the run that is registered, whatever its publication serves now."""
    rungs.publish(ME)
    rungs.publish(TEAM, 7)
    await _call(rungs)
    mine = rungs.control('me')
    rungs.publish(ME, 2, source=False)
    for require in ('task.data', 'task.monitor'):
        assert await _attach(rungs.ts, ADDRESS, _caller(), require) is mine
    await rungs.unpublish(ME)
    with pytest.raises(TaskError) as refused:
        await _attach(rungs.ts, ADDRESS, _caller())
    assert refused.value.code == TaskError.NOT_REGISTERED and rungs.control('team') is None


@pytest.mark.parametrize('name', [ADDRESS, 'acme.docBrain'])
async def test_a_read_never_describes_a_withdrawn_run(rungs, monkeypatch, name):
    """D11. The run an unpublish could not end is passed over, and the read changes nothing."""
    rungs.publish(ME)
    rungs.publish(TEAM, 7)
    await _call(rungs)
    mine = rungs.control('me')
    monkeypatch.setattr(rungs.ts, 'remove_task', AsyncMock(side_effect=RuntimeError('store hiccup')))
    with pytest.raises(RuntimeError, match='1 hold'):
        await rungs.unpublish(ME)

    read = await rungs.ts.resolve_target(_caller(), name, 'task.data', mode=RESOLVE_READ)
    assert (read.control, read.pin.rung, read.pin.version) == (None, 'team', 7)
    with pytest.raises(TaskError) as refused:
        await rungs.ts.resolve_target(_caller(), f'@me/{name}', 'task.data', mode=RESOLVE_READ)
    assert refused.value.code == TaskError.NOT_REGISTERED
    assert rungs.ts._task_control.get(mine.key) is mine

    # Published again, the personal rung answers the read and the call alike
    rungs.publish(ME, 2)
    read = await rungs.ts.resolve_target(_caller(), name, 'task.data', mode=RESOLVE_READ)
    assert (read.control, read.pin.rung, read.pin.version) == (None, 'me', 2)
    body = await _call(rungs, name=name)
    assert (body['resolved'], body['version']) == ('@me', 2)


async def test_a_read_passes_over_a_publication_withdrawn_while_it_is_read(rungs, monkeypatch):
    """D11. The @me publication goes while the read has its artifact: what it describes is the next rung's."""
    rungs.publish(ME)
    rungs.publish(TEAM, 7)
    _once(monkeypatch, rungs.ts, '_read_pin', lambda: rungs.unpublish(ME))
    read = await rungs.ts.resolve_target(_caller(), ADDRESS, 'task.data', mode=RESOLVE_READ)
    assert (read.control, read.pin.rung, read.pin.version) == (None, 'team', 7)


async def test_a_read_passes_over_a_withdrawn_run_found_among_several(rungs, monkeypatch):
    """D11. Two runs and no default: the one on the published version is chosen, and it was withdrawn since."""
    rungs.publish(ME)
    await _call(rungs)
    rungs.publish(ME, 2, pipeline=_no_default())
    await _call(rungs, 'tool', 'acme.docBrain.prompt_1')
    assert sorted((c.source, c.version) for c in rungs.ts._task_control.values()) == [('prompt_1', 2), ('webhook_1', 1)]
    read = await rungs.ts.resolve_target(_caller(), 'acme.docBrain', 'task.data', mode=RESOLVE_READ)
    assert (read.control.source, read.control.version) == ('prompt_1', 2)

    monkeypatch.setattr(rungs.ts, 'remove_task', AsyncMock(side_effect=RuntimeError('store hiccup')))
    with pytest.raises(RuntimeError, match='2 hold'):
        await rungs.unpublish(ME)
    rungs.publish(ME, 2, pipeline=_no_default())
    read = await rungs.ts.resolve_target(_caller(), 'acme.docBrain', 'task.data', mode=RESOLVE_READ)
    assert (read.control, read.pin.rung, read.pin.version) == (None, 'me', 2)


@pytest.mark.parametrize('name', [ADDRESS, 'acme.docBrain'])
async def test_a_read_goes_on_to_the_callers_run_on_a_later_rung_past_a_withdrawn_one(rungs, monkeypatch, name):
    """D11. The @me run an unpublish has yet to end stood in the walk's way: the read described the team's publication
    instead of the caller's live team run, which a restart may have given other parameters.
    """
    rungs.publish(ME)
    rungs.publish(TEAM, 7)
    await _call(rungs)
    await _call(rungs, name=f'=team/team-1/{ADDRESS}')
    mine, team = rungs.control('me'), rungs.control('team')
    assert mine is not None and team is not None
    monkeypatch.setattr(rungs.ts, 'remove_task', AsyncMock(side_effect=RuntimeError('store hiccup')))
    with pytest.raises(RuntimeError, match='1 hold'):
        await rungs.unpublish(ME)
    assert rungs.ts._task_control.get(mine.key) is mine and rungs.ts._is_withdrawn(mine)

    read = await rungs.ts.resolve_target(_caller(), name, 'task.data', mode=RESOLVE_READ)
    assert (read.control, read.pin) == (team, None)
    assert rungs.ts._task_control.get(mine.key) is mine


async def test_a_superseded_refusal_reads_the_store_outside_the_start_gate(rungs, monkeypatch):
    """D5. A run that drives itself keeps its version: the read for a withdrawal holds no call behind the gate."""
    from ai.modules.task import task_server as task_server_module

    rungs.publish(ME)
    await _call(rungs)
    rungs.publish(ME, 2)
    monkeypatch.setattr(task_server_module.TaskServer, '_drives_itself', staticmethod(lambda *a, **k: True))
    gates, read = [], rungs.ts._no_longer_serves

    async def noting_the_gates(*args, **kwargs):
        gates.append(dict(rungs.ts._engines._control_starts))
        return await read(*args, **kwargs)

    monkeypatch.setattr(rungs.ts, '_no_longer_serves', noting_the_gates)
    with pytest.raises(TaskError) as refused:
        await _call(rungs, 'tool')
    assert refused.value.reason == 'superseded' and gates == [{}]


@pytest.mark.parametrize(('name', 'expected'), [(ADDRESS, 1), ('acme.docBrain', 3)])
async def test_a_call_its_me_run_answers_reads_no_more_than_before(rungs, name, expected):
    """D12. The rungs after @me are read only when that run cannot serve."""
    for audience in (ME, TEAM, PUBLIC):
        rungs.publish(audience)
    await _call(rungs, name=name)
    reads = []
    real = rungs.deployments.publish_of_app

    async def counted(org_id, kind, app_id):
        if kind == 'pipe':
            reads.append(1)
        return await real(org_id, kind, app_id)

    rungs.deployments.publish_of_app = counted
    assert (await _call(rungs, name=name))['resolved'] == '@me'
    assert len(reads) == expected


@pytest.mark.parametrize('by', ['call', 'status'])
async def test_a_run_a_call_drops_is_told_ended_once(rungs, monkeypatch, by):
    """D13. The name meets its @me run between the withdrawal's stamp and the end of the run: one begin, one end.

    And one removal on the dashboard: before, the call dropped the run and the withdrawal found it gone, so neither
    told the dashboard it was removed.
    """
    from .test_restart_in_place import _removals, _task_events, _task_listener

    rungs.publish(ME)
    rungs.publish(TEAM, 7)
    await _call(rungs)
    mine = rungs.control('me')
    listener = _task_listener(rungs.ts)
    removed = _removals(rungs.ts)
    remove, answers = rungs.ts.remove_task, []

    async def met_by_a_call(key, **kwargs):
        if not answers:
            answers.append(None)
            if by == 'call':
                answers[0] = (await _call(rungs))['resolved']
            else:
                with pytest.raises(TaskError) as refused:
                    await rungs.ts.resolve_target(_caller(), ADDRESS, 'task.monitor', mode=RESOLVE_ATTACH)
                answers[0] = refused.value.reason
        return await remove(key, **kwargs)

    monkeypatch.setattr(rungs.ts, 'remove_task', met_by_a_call)
    await rungs.unpublish(ME)
    assert answers == ['@team' if by == 'call' else 'unpublished'] and mine.key not in rungs.ts._task_control
    assert [event[0] for event in _task_events(listener) if event[1] == mine.key] == ['end']
    await asyncio.gather(*rungs.ts._release_tasks)
    assert removed == [mine.id]


async def test_a_call_cancelled_while_a_dropped_runs_end_goes_out_still_tells_every_listener(rungs, monkeypatch):
    """D13. The call that tells the withdrawn run ended is cancelled while the end goes out to the first listener.

    Before, the second listener never heard the end: it counted as told once it began to go out, so the withdrawal
    sent none either, and that listener read the run as running.
    """
    from .test_restart_in_place import _task_events, _task_listener

    rungs.publish(ME)
    rungs.publish(TEAM, 7)
    await _call(rungs)
    mine = rungs.control('me')
    first, second = _task_listener(rungs.ts), _task_listener(rungs.ts)
    rungs.ts._connections = {1: first, 2: second}
    entered, gate = asyncio.Event(), asyncio.Event()

    async def slow_to_take_the_end(name, **kwargs):
        if kwargs.get('body', {}).get('action') == 'end':
            entered.set()
            await gate.wait()

    first.send_event.side_effect = slow_to_take_the_end
    remove, calls = rungs.ts.remove_task, []

    async def met_by_a_call(key, **kwargs):
        if not calls:
            calls.append(asyncio.ensure_future(_call(rungs)))
            await asyncio.wait_for(entered.wait(), 5)
            calls[0].cancel()
            gate.set()
        return await remove(key, **kwargs)

    monkeypatch.setattr(rungs.ts, 'remove_task', met_by_a_call)
    await asyncio.wait_for(rungs.unpublish(ME), 5)
    with pytest.raises(asyncio.CancelledError):
        await calls[0]
    assert mine.key not in rungs.ts._task_control
    for listener in (first, second):
        assert [event[0] for event in _task_events(listener) if event[1] == mine.key] == ['end']


@pytest.mark.parametrize('name', [ADDRESS, f'@me/{ADDRESS}'])
async def test_a_one_frame_request_whose_engine_never_runs_it_counts_as_failed_by_either_name(rungs, monkeypatch, name):
    """Before, by a bare name the wait for the engine came before the frame was counted: the failure was in no total."""
    from ai.modules.task.commands.cmd_data import DataCommands
    from ai.modules.task.task_engine import TaskEngine

    rungs.publish(ME)
    counted, note = [], DataCommands._note_processed

    def noting(control, arguments, succeeded):
        counted.append((control.rung, succeeded))
        note(control, arguments, succeeded)

    real = TaskEngine.wait_for_running

    async def never_runs_a_request(self, start=False):
        # The start went through; the request's own wait for a running engine gives up
        if start:
            return await real(self, start=start)
        raise TimeoutError('the engine emitted nothing')

    monkeypatch.setattr(DataCommands, '_note_processed', staticmethod(noting))
    monkeypatch.setattr(TaskEngine, 'wait_for_running', never_runs_a_request)
    with pytest.raises(TaskError) as refused:
        await _call(rungs, 'process', name=name)
    assert refused.value.code == TaskError.ENGINE_START_FAILED
    assert counted == [('me', False)]


async def test_a_pinned_run_a_call_drops_is_told_ended_once(rungs, monkeypatch):
    """D13 for ``:1``: the version is published again by then, and the call still meets the withdrawn run."""
    from .test_restart_in_place import _task_events, _task_listener

    rungs.publish(ME)
    rungs.publish(ME, 2)
    await _call(rungs, name=f'{ADDRESS}:1')
    pinned = rungs.control('me')
    listener = _task_listener(rungs.ts)
    remove, refusals = rungs.ts.remove_task, []

    async def met_by_a_call(key, **kwargs):
        if not refusals:
            rungs.publish(ME, 2)
            with pytest.raises(TaskError) as refused:
                await _call(rungs, name=f'{ADDRESS}:1')
            refusals.append(refused.value.reason)
        return await remove(key, **kwargs)

    monkeypatch.setattr(rungs.ts, 'remove_task', met_by_a_call)
    await rungs.unpublish(ME)
    assert refusals == ['unpublished'] and pinned.key not in rungs.ts._task_control
    assert [event[0] for event in _task_events(listener) if event[1] == pinned.key] == ['end']


# =============================================================================
# A RUN MOVES TO THE VERSION ITS RUNG PUBLISHES, AND ONLY TO THAT ONE
# =============================================================================

# A call by each of these names is answered on the rung it is paired with
NAMES = [(ADDRESS, ME), (f'@me/{ADDRESS}', ME), (f'=team/team-1/{ADDRESS}', TEAM), (f'@public/{ADDRESS}', PUBLIC)]


async def _on_version_1(rungs, audience):
    """The caller's run of ``audience``'s version 1, and version 2 published since."""
    rungs.publish(audience)
    await _call(rungs, name=ADDRESS)
    control = rungs.control(RUNG_OF[audience][1:])
    rungs.publish(audience, 2)
    rungs.sent.clear()
    return control


def _then_publish(monkeypatch, rungs, audience, *versions, after=1):
    """The publisher goes on to ``versions``, one after each read of the publications from the ``after``-th on."""
    from ai.modules.task import task_server as task_server_module

    real, reads, left = task_server_module.resolve_pins, [], list(versions)

    async def resolve_pins(*args, **kwargs):
        answer = await real(*args, **kwargs)
        reads.append(1)
        if len(reads) >= after and left:
            rungs.publish(audience, left.pop(0))
        return answer

    monkeypatch.setattr(task_server_module, 'resolve_pins', resolve_pins)


@pytest.mark.parametrize('after', [1, 2], ids=['before-the-checks', 'during-the-checks'])
@pytest.mark.parametrize('door', ['submit', 'open', 'process', 'tool'])
@pytest.mark.parametrize(('name', 'audience'), NAMES)
async def test_a_rollback_while_a_call_moves_the_run_is_answered_by_the_version_published_now(
    rungs, monkeypatch, name, audience, door, after
):
    """D1, D2. Before: "Version 1 still runs", or an answer from version 2, which the rung had left."""
    mine = await _on_version_1(rungs, audience)
    _then_publish(monkeypatch, rungs, audience, 1, after=after)
    body = await _call(rungs, door, name)
    assert mine.version == 1 and _instructions(mine) == ['v1']
    assert [sent[0] for sent in rungs.sent] == [mine.task]
    assert door != 'submit' or (body['version'], body['token']) == (1, mine.control_id)
    _nothing_left(rungs)


@pytest.mark.parametrize('refusal', ['subscription', 'roots'])
@pytest.mark.parametrize('door', ['submit', 'tool'])
@pytest.mark.parametrize('name', [ADDRESS, f'@public/{ADDRESS}'])
async def test_a_refusal_by_the_version_rolled_back_from_is_not_the_answer(rungs, monkeypatch, refusal, door, name):
    """D1. The caller's @public run is on version 1; version 2, which refuses this caller (no subscription, or roots
    that @public never runs), was published and rolled back while the call read it. Before: version 2's refusal,
    though version 1 served throughout. Now the rung is read again on that refusal, and its run of version 1 answers.
    """
    from ai.account.base import SubscriptionRequiredError
    from ai.modules.task import store_gate

    rungs.publish(PUBLIC)
    await _call(rungs, name=ADDRESS)
    mine = rungs.control('public')
    v2 = _pipeline(instructions=['v2'])
    if refusal == 'roots':
        v2 = {**v2, 'roots': ['=team/team-1']}
    else:
        asked = []

        async def unsubscribed(listing, **kwargs):
            asked.append(1)
            return SubscriptionRequiredError('subscribe') if len(asked) == 1 else None

        monkeypatch.setattr(store_gate, 'subscription_refusal', unsubscribed)
    rungs.publish(PUBLIC, 2, pipeline=v2)
    rungs.sent.clear()
    _then_publish(monkeypatch, rungs, PUBLIC, 1)

    body = await _call(rungs, door, name)
    assert (mine.version, _instructions(mine)) == (1, ['v1'])
    assert [sent[0] for sent in rungs.sent] == [mine.task]
    assert door != 'submit' or (body['version'], body['token']) == (1, mine.control_id)
    _nothing_left(rungs)


@pytest.mark.parametrize('refusal', ['subscription', 'roots'])
async def test_a_refusal_by_the_version_still_published_stands(rungs, monkeypatch, refusal):
    """D1. No rollback: version 2's refusal is the answer, read once more, and the run stays on version 1."""
    from ai.account.base import SubscriptionRequiredError
    from ai.modules.task import store_gate

    rungs.publish(PUBLIC)
    await _call(rungs, name=ADDRESS)
    mine = rungs.control('public')
    v2 = _pipeline(instructions=['v2'])
    if refusal == 'roots':
        v2 = {**v2, 'roots': ['=team/team-1']}
    else:
        monkeypatch.setattr(
            store_gate, 'subscription_refusal', AsyncMock(return_value=SubscriptionRequiredError('subscribe'))
        )
    rungs.publish(PUBLIC, 2, pipeline=v2)
    with pytest.raises((SubscriptionRequiredError, PermissionError)):
        await _call(rungs, name=f'@public/{ADDRESS}')
    assert mine.version == 1 and rungs.moves() == []


async def test_a_store_that_cannot_be_read_after_the_checks_fails_the_call_and_moves_nothing(rungs, monkeypatch):
    """D2. The read after the new version's checks is what keeps a move off a version just rolled back: when it cannot
    be made the call fails, and the run stays on its version with no record of a move. The next call moves it.
    """
    from ai.account.store import StorageError
    from ai.modules.task import task_server as task_server_module

    mine = await _on_version_1(rungs, ME)
    real_build, real_pins = task_server_module.TaskServer._build_spec, task_server_module.resolve_pins

    async def store_down(*args, **kwargs):
        raise StorageError('store hiccup')

    async def checks_then_store_down(self, *args, **kwargs):
        shape = await real_build(self, *args, **kwargs)
        if args and getattr(args[0], 'version', None) == 2:
            monkeypatch.setattr(task_server_module, 'resolve_pins', store_down)
        return shape

    with monkeypatch.context() as patched:
        patched.setattr(task_server_module.TaskServer, '_build_spec', checks_then_store_down)
        with pytest.raises(StorageError):
            await _call(rungs)
        monkeypatch.setattr(task_server_module, 'resolve_pins', real_pins)
    assert (mine.version, _instructions(mine), mine.unlogged_moves, rungs.sent) == (1, ['v1'], [], [])
    body = await _call(rungs)
    assert (body['version'], mine.version) == (2, 2)


@pytest.mark.parametrize('after', [1, 2], ids=['before-the-checks', 'during-the-checks'])
async def test_a_rung_that_goes_on_to_a_third_version_is_answered_by_it(rungs, monkeypatch, after):
    """D1, D2. The run goes from version 1 to 3 and is never put on version 2."""
    mine = await _on_version_1(rungs, TEAM)
    _then_publish(monkeypatch, rungs, TEAM, 3, after=after)
    body = await _call(rungs, name=f'=team/team-1/{ADDRESS}')
    assert (body['version'], mine.version, _instructions(mine)) == (3, 3, ['v3'])
    assert [line for line in _log_lines(rungs) if 'repointed' in line] == [
        line for line in _log_lines(rungs) if 'from version 1 to version 3' in line
    ]


async def test_a_call_that_names_the_version_is_served_it_after_the_rollback(rungs, monkeypatch):
    """D1, D2. ``:2`` was the published version when the call read it: it is served version 2, as a run pinned to it."""
    mine = await _on_version_1(rungs, ME)
    _then_publish(monkeypatch, rungs, ME, 1)
    body = await _call(rungs, name=f'{ADDRESS}:2')
    [pinned] = [c for c in rungs.ts._task_control.values() if c.pinned]
    assert (body['version'], body['token'], pinned.version) == (2, pinned.control_id, 2)
    assert mine.version == 1


async def test_a_call_that_names_the_version_still_needs_the_permission_a_pinned_run_needs(rungs, monkeypatch):
    """D1. After the rollback ``:2`` is no longer the published version: the team's readers may not pin it."""
    reader = _team_reader(['task.data'])
    rungs.publish(TEAM)
    await _call(rungs, account=reader)
    rungs.publish(TEAM, 2)
    _then_publish(monkeypatch, rungs, TEAM, 1)
    with pytest.raises(PermissionError, match='task.control'):
        await _call(rungs, name=f'=team/team-1/{ADDRESS}:2', account=reader)


@pytest.mark.parametrize(('audience', 'later', 'tried'), [(ME, TEAM, '@me'), (TEAM, PUBLIC, '=team/team-1')])
async def test_a_call_that_names_only_the_version_stays_on_the_rung_first_picked(
    rungs, monkeypatch, audience, later, tried
):
    """D2. ``:2`` picked a rung; it is unpublished while the call moves the run, and a later rung publishes 2 as well."""
    from ai.modules.task import task_server as task_server_module

    mine = await _on_version_1(rungs, audience)
    rungs.publish(later, 2)

    async def unpublished():
        rungs.remove_row(audience)

    # The first read picks the rung, the second finds its run; then it goes, before the run is moved
    _once(monkeypatch, task_server_module, 'resolve_pins', unpublished, at=2)
    with pytest.raises(TaskError) as refused:
        await _call(rungs, name=f'{ADDRESS}:2')
    assert (refused.value.code, refused.value.rungsTried) == (TaskError.NOT_REGISTERED, [tried])
    assert rungs.sent == [] and rungs.control(RUNG_OF[later][1:]) is None and mine.version == 1
    _nothing_left(rungs)


async def test_a_version_that_fails_its_checks_and_is_rolled_back_meanwhile_fails_no_call(rungs, monkeypatch):
    """D1. Version 2 cannot run; its publisher puts version 1 back while a call is finding that out."""
    mine = await _on_version_1(rungs, ME)
    broken = _pipeline(instructions=['v2'])
    del broken['schema']
    rungs.publish(ME, 2, pipeline=broken)
    _then_publish(monkeypatch, rungs, ME, 1, after=2)
    body = await _call(rungs)
    assert (body['version'], body['token']) == (1, mine.control_id)


@pytest.mark.parametrize(('name', 'audience'), NAMES)
async def test_a_rung_that_never_settles_ends_the_call_at_the_fifth_look(rungs, monkeypatch, name, audience):
    """D2, D3. The version moves on at every read: five looks, then today's refusal, and the run where it was."""
    mine = await _on_version_1(rungs, audience)
    _then_publish(monkeypatch, rungs, audience, *[3, 2] * 20)
    looks, resolve = [], rungs.ts.resolve_target

    async def look(*args, **kwargs):
        looks.append(1)
        return await resolve(*args, **kwargs)

    rungs.ts.resolve_target = look
    with pytest.raises(TaskError, match='Version 1 of .* still runs') as refused:
        await _call(rungs, name=name)
    assert (refused.value.reason, len(looks), mine.version, rungs.sent) == ('superseded', 5, 1, [])
    _nothing_left(rungs)


async def test_a_rung_unpublished_while_its_run_moves_is_not_said_to_still_run(rungs, monkeypatch):
    """D3. The call names its rung, which now publishes nothing."""
    await _on_version_1(rungs, ME)
    _withdraw_at(monkeypatch, rungs, 'moving')
    from ai.modules.task import task_server as task_server_module

    _once(monkeypatch, task_server_module, 'resolve_pins', lambda: rungs.release(ME), at=3)
    with pytest.raises(TaskError) as refused:
        await _call(rungs, name=f'@me/{ADDRESS}')
    assert refused.value.code == TaskError.NOT_REGISTERED and 'still runs' not in str(refused.value)


def _while_checked(monkeypatch, act):
    """Run ``act`` once, after the new version passed its checks and before the rung is read again."""
    from ai.modules.task.task_server import TaskServer

    _once(monkeypatch, TaskServer, '_build_spec', act)


@pytest.mark.parametrize(('name', 'audience'), NAMES[:3])
async def test_a_run_that_ends_while_a_call_moves_it_is_not_said_to_still_run(rungs, monkeypatch, name, audience):
    """D3. The caller's run is stopped meanwhile: the call starts the version its rung publishes."""
    mine = await _on_version_1(rungs, audience)
    _while_checked(monkeypatch, lambda: rungs.ts.remove_task(mine.key, reason='user'))
    body = await _call(rungs, name=name)
    assert body['version'] == 2 and body['token'] != mine.control_id


async def test_a_move_waits_for_a_restart_that_began_while_the_rung_was_read_again(rungs, monkeypatch):
    """D2. Nothing else is changing the run when the new version goes on it."""
    from ai.modules.task.task_server import TaskServer

    mine = await _on_version_1(rungs, ME)
    busy, seen, apply = asyncio.Event(), [], TaskServer._apply_spec

    async def restart_begins():
        mine.restarting = busy
        asyncio.get_running_loop().call_later(0.01, restart_ends)

    def restart_ends():
        mine.restarting = None
        busy.set()

    async def applied(self, *args):
        seen.append(busy.is_set())
        return await apply(self, *args)

    monkeypatch.setattr(TaskServer, '_apply_spec', applied)
    _once(monkeypatch, TaskServer, '_left_version', restart_begins, at=2)
    assert (await _call(rungs))['version'] == 2
    assert seen == [True]


@pytest.mark.parametrize('rolled_back', [True, False])
async def test_the_failed_checks_of_a_version_are_told_to_the_caller_or_said_in_the_server_log(
    rungs, monkeypatch, rolled_back
):
    """D1, C3.2. Told to the caller when the store cannot say whether the version was rolled back."""
    from ai.account.store import StorageError
    from ai.modules.task.task_server import TaskServer

    await _on_version_1(rungs, ME)
    broken = _pipeline(instructions=['v2'])
    del broken['schema']
    rungs.publish(ME, 2, pipeline=broken)
    if rolled_back:
        _then_publish(monkeypatch, rungs, ME, 1, after=2)
        assert (await _call(rungs))['version'] == 1
        assert [line for line in _log_lines(rungs) if 'v2 of' in line and 'format marker' in line]
        return
    real, reads = TaskServer._left_version, []

    async def left_version(self, *args):
        reads.append(1)
        if len(reads) == 2:
            raise StorageError('store down')
        return await real(self, *args)

    monkeypatch.setattr(TaskServer, '_left_version', left_version)
    with pytest.raises(TaskError, match='format marker'):
        await _call(rungs)


async def test_a_call_by_run_id_is_looked_up_once(rungs, monkeypatch):
    """D2. A run id means that run: no refusal of it makes the call look for another."""
    mine = await _on_version_1(rungs, ME)
    looks = []

    async def lost(*args, **kwargs):
        looks.append(1)
        error = TaskError(TaskError.ENGINE_UNAVAILABLE, 'lost', reason='superseded')
        error.left_copy = LeftCopy('@me v1', 'its rung publishes v2 now', 'me')
        raise error

    rungs.ts.resolve_target = lost
    with pytest.raises(TaskError, match='lost'):
        await _call(rungs, name=mine.control_id)
    assert looks == [1]


# ---- What a move tells and leaves behind -------------------------------------


def _log_lines(rungs):
    return [str(call.args[0]) for call in rungs.ts.debug_message.call_args_list]


def _versions_told(listener):
    """The ``(action, version)`` of every task-channel event ``listener`` received, in order."""
    sent = [call.kwargs['body'] for call in listener.send_event.await_args_list if call.args[0] == 'apaevt_task']
    return [(body['action'], body.get('version')) for body in sent]


async def _told_begun(control):
    """Its engine tells the run began, as a real start does."""
    from .test_task_lifecycle_events import _engine_says

    await _engine_says(control.task, 'begin')


@pytest.mark.parametrize('late', [False, True], ids=['end-at-once', 'end-before-the-next-begin'])
async def test_the_end_of_a_move_names_the_version_that_ended(rungs, late):
    """D4. Before: the end of version 1's run named version 2."""
    from .test_restart_in_place import _task_listener
    from .test_task_lifecycle_events import _Writer

    rungs.publish(ME)
    await _call(rungs)
    mine = rungs.control('me')
    await _told_begun(mine)
    listener = _task_listener(rungs.ts)
    if late:
        # The move's own end does not get through; the next run's begin finds the old one still open
        rungs.ts._announce_ended = AsyncMock()
    rungs.publish(ME, 2, pipeline=_pipeline(extra=_PROMPT_2))
    await _call(rungs)
    mine.task._run_logs[mine.key] = writer = _Writer(chapter=1)
    await _told_begun(mine)
    assert mine.version == 2
    assert _versions_told(listener) == [('end', 1), ('begin', 2)]

    # The run on version 2 ends by its own engine: that end names version 2, in its log too
    from .test_task_lifecycle_events import _engine_says

    mine.version = 3
    await _engine_says(mine.task, 'end', reason='ttl')
    assert _versions_told(listener)[-1] == ('end', 2)
    assert [event['body']['version'] for event in writer.appended] == [2, 2]


async def test_the_end_after_a_move_on_the_same_engine_names_the_new_version(rungs):
    """D4. The run went on as version 2 (its listeners heard ``restart``), so version 2 is what ends."""
    from .test_restart_in_place import _task_listener
    from .test_task_lifecycle_events import _engine_says

    rungs.publish(ME)
    await _call(rungs)
    mine = rungs.control('me')
    await _told_begun(mine)
    listener = _task_listener(rungs.ts)
    rungs.publish(ME, 2)
    await _call(rungs)
    await _engine_says(mine.task, 'end', reason='ttl')
    assert _versions_told(listener) == [('restart', 2), ('end', 2)]


class _Log:
    """An open run log that keeps its ``restart`` markers."""

    def __init__(self, *, live=True, fails=False):
        self.is_live, self.fails, self.last_seq, self.markers = live, fails, 7, []

    def append_restart(self, **fields):
        if self.fails:
            raise OSError('disk full')
        self.markers.append(fields)


def _moved_by(mine, user='user-a', old=1, new=2):
    return {'user': user, 'controlId': mine.key, 'fromVersion': old, 'toVersion': new}


@pytest.fixture
def server_log(monkeypatch):
    """The warnings of the server log; no run log is open unless the test opens one."""
    from ai.modules.task import run_log, task_server

    monkeypatch.setattr(task_server, 'live_writer', lambda *stream: None)
    lines = []
    monkeypatch.setattr(run_log, 'warning', lines.append)
    return lines


@pytest.mark.parametrize('extra', [None, '_PROMPT_2'], ids=['same-engine', 'another-engine'])
async def test_a_move_is_recorded_once_in_the_runs_open_log(rungs, monkeypatch, extra):
    """D5. Before: one debug line, which the default log level drops."""
    from ai.modules.task import task_server as task_server_module

    log, asked = _Log(), []
    rungs.publish(ME)
    await _call(rungs)
    mine = rungs.control('me')
    monkeypatch.setattr(task_server_module, 'live_writer', lambda *stream: asked.append(stream) or log)
    rungs.publish(ME, 2, pipeline=_pipeline(instructions=['v2'], extra=extra and _PROMPT_2))
    await _call(rungs)
    await _call(rungs)
    assert log.markers == [_moved_by(mine)] and mine.unlogged_moves == []
    assert asked == [('=user/user-a', 'docBrain', 'webhook_1', mine.run_kind, None)]


async def test_a_refused_move_and_a_run_already_moved_leave_no_record(rungs, monkeypatch):
    """D5. One move, one record: not for a rollback met on the way, nor for the call that comes second."""
    mine = await _on_version_1(rungs, ME)
    log = _Log()
    from ai.modules.task import task_server as task_server_module

    monkeypatch.setattr(task_server_module, 'live_writer', lambda *stream: log)
    with monkeypatch.context() as patched:
        _then_publish(patched, rungs, ME, 1)
        await _call(rungs)
    assert log.markers == [] and mine.unlogged_moves == []
    rungs.publish(ME, 2)
    await asyncio.gather(_call(rungs), _call(rungs), _call(rungs))
    assert log.markers == [_moved_by(mine)]


async def test_a_move_made_while_the_log_is_closed_is_recorded_when_it_opens(rungs, server_log):
    """D5. The engine had stopped: the record waits on the run, and goes into the next log, once."""
    mine = await _on_version_1(rungs, ME)
    await _call(rungs)
    assert mine.unlogged_moves == [_moved_by(mine)]
    engine, log = mine.task, _Log()
    engine._run_logs[mine.key] = log
    assert await engine._run_log_for(mine.key) is log and await engine._run_log_for(mine.key) is log
    assert log.markers == [_moved_by(mine)] and mine.unlogged_moves == [] and server_log == []


async def test_a_record_that_cannot_be_written_is_said_in_the_server_log_and_fails_no_call(
    rungs, monkeypatch, server_log
):
    """D6. The log refuses the write."""
    from ai.modules.task import task_server as task_server_module

    mine = await _on_version_1(rungs, ME)
    monkeypatch.setattr(task_server_module, 'live_writer', lambda *stream: _Log(fails=True))
    assert (await _call(rungs))['version'] == 2
    assert len(server_log) == 1 and mine.key in server_log[0]
    assert 'from version 1 to version 2 by user-a: disk full' in server_log[0]


async def test_a_record_the_log_refuses_is_written_with_the_runs_next_event(rungs, monkeypatch, server_log):
    """D5. Before: the record left the run before the write, so a refused write lost who moved it and between which
    versions. It now stays on the run until its log takes it, and the refusal is said in the server log once.
    """
    from ai.modules.task import task_server as task_server_module

    mine = await _on_version_1(rungs, ME)
    log = _Log(fails=True)
    monkeypatch.setattr(task_server_module, 'live_writer', lambda *stream: log)
    assert (await _call(rungs))['version'] == 2
    assert log.markers == [] and [m['toVersion'] for m in mine.unlogged_moves] == [2] and len(server_log) == 1

    # Still refused at the next event: kept, and not said again
    engine = mine.task
    engine._run_logs[mine.key] = log
    await engine._run_log_for(mine.key)
    assert log.markers == [] and len(mine.unlogged_moves) == 1 and len(server_log) == 1

    # The log takes it at the event after that: written once, as it was made
    log.fails = False
    await engine._run_log_for(mine.key)
    await engine._run_log_for(mine.key)
    assert log.markers == [_moved_by(mine)] and mine.unlogged_moves == [] and len(server_log) == 1


async def test_a_record_waits_past_a_launch_that_could_not_open_the_log(rungs, server_log):
    """D5. One launch runs unlogged; the next one opens the log, and the marker goes into it."""
    mine = await _on_version_1(rungs, ME)
    engine = mine.task
    engine._run_log_failed.add(mine.key)
    await _call(rungs)
    assert await engine._run_log_for(mine.key) is None
    engine._run_log_failed.clear()
    engine._run_logs[mine.key] = log = _Log()
    await engine._run_log_for(mine.key)
    assert log.markers == [_moved_by(mine)] and server_log == []


async def test_a_record_whose_run_ends_first_is_said_in_the_server_log(rungs, server_log):
    """D6. The run ends before its log opens again."""
    await _on_version_1(rungs, ME)
    await _call(rungs)
    await rungs.unpublish(ME)
    assert len(server_log) == 1 and 'from version 1 to version 2 by user-a' in server_log[0]


async def test_a_move_whose_run_is_removed_while_its_old_engine_stops_is_recorded(rungs, monkeypatch):
    """D5. The record is in the old engine's log, open until that engine has stopped."""
    from ai.modules.task import task_server as task_server_module
    from ai.modules.task.task_engine import TaskEngine

    rungs.publish(ME)
    await _call(rungs)
    mine, log, stop = rungs.control('me'), _Log(), TaskEngine.stop_task
    monkeypatch.setattr(task_server_module, 'live_writer', lambda *stream: log)
    rungs.publish(ME, 2, pipeline=_pipeline(extra=_PROMPT_2))

    async def stopping(self, reason='user'):
        await stop(self, reason)
        log.is_live = False
        if reason == 'restart':
            await rungs.unpublish(ME)

    monkeypatch.setattr(TaskEngine, 'stop_task', stopping)
    with pytest.raises(TaskError):
        await _call(rungs)
    assert log.markers == [_moved_by(mine)] and mine.unlogged_moves == []


# =============================================================================
# AN ENGINE THAT FAILS TO START ANSWERS EVERY CALL WAITING ON THAT START
# =============================================================================


#: How an engine that was launched and never served a request ends, and what its start raises
ENDINGS = {
    'fails': (TaskError.STOPPED, 'The shared engine failed to start'),
    'exits': (TaskError.COMPLETED, 'Task has already completed'),
    'hangs': (TaskError.ENGINE_START_FAILED, 'did not confirm running'),
}


def _starts(rungs, monkeypatch, *outcomes):
    """
    What the next engine starts come to, in turn; a start after the last one succeeds. Returns the starts made.

    ``'fails'``: the engine ends before it runs. ``'exits'``: so, with exit code 0. ``'hangs'``: it never
    confirms running. ``'raises'``: it cannot be launched. ``'refused'``: the one
    caller is. ``'cancelled'``: the start is. Each holds until every waiting call has had its turn.
    """
    from ai.modules.task.task_engine import TaskEngine
    from ai.modules.task.types import EngineState

    real_start, real_wait, made, ends = TaskEngine.start_task, TaskEngine.wait_for_running, [], {}

    async def start(self):
        outcome = outcomes[len(made)] if len(made) < len(outcomes) else 'runs'
        made.append(self)
        for _ in range(60):
            await asyncio.sleep(0)
        if outcome == 'refused':
            # Whatever its start raises, an engine whose start did not finish reads FAILED
            self.state = EngineState.FAILED
            raise TaskPermissionDenied('no credit')
        if outcome == 'cancelled':
            raise asyncio.CancelledError
        if outcome == 'raises':
            self.state = EngineState.FAILED
            raise OSError(2, 'no launcher')
        if outcome in ENDINGS:
            ends[self] = outcome
            self.state = EngineState.STARTING
            return
        await real_start(self)

    async def wait(self, **kwargs):
        if self in ends:
            for _ in range(60):
                await asyncio.sleep(0)
            if ends[self] == 'hangs':
                raise TimeoutError('No subprocess events received')
            self.state = EngineState.FAILED if ends[self] == 'fails' else EngineState.STOPPED
            # Its process ended: the engine's own teardown takes it out of the pool
            rungs.ts._drop_engine(self)
            raise TaskError(*ENDINGS[ends[self]])
        await real_wait(self, **kwargs)

    monkeypatch.setattr(TaskEngine, 'start_task', start)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', wait)
    return made


async def _ask(rungs, times, name=ADDRESS):
    """``times`` calls at once: what each got, its version or its error."""
    answers = await asyncio.gather(*[_call(rungs, name=name) for _ in range(times)], return_exceptions=True)
    return [a['version'] if isinstance(a, dict) else a for a in answers]


@pytest.mark.parametrize('outcome', ['fails', 'exits', 'hangs', 'raises'])
async def test_every_call_waiting_on_a_start_that_fails_gets_that_failure(rungs, monkeypatch, outcome):
    """D13, D14. Before: each call in turn started the engine again and waited for it to fail again."""
    rungs.publish(ME)
    made = _starts(rungs, monkeypatch, outcome)
    errors = await _ask(rungs, 5)
    assert len(made) == 1 and len({id(e) for e in errors}) == 5
    assert len({(type(e), str(e), getattr(e, 'code', None)) for e in errors}) == 1
    code, said = ENDINGS.get(outcome, (None, '[Errno 2] no launcher'))
    assert said in str(errors[0]) and getattr(errors[0], 'code', None) == code
    # What the error names beside its sentence is on every copy of it
    assert len({getattr(e, 'engineKey', None) for e in errors}) == 1
    assert (getattr(errors[0], 'engineKey', None) is not None) is (outcome == 'hangs')

    # Nothing is kept: the next call starts afresh
    _nothing_left(rungs)
    assert await _ask(rungs, 1) == [1] and len(made) == 2


async def test_calls_waiting_on_a_start_that_succeeds_share_one_engine(rungs, monkeypatch):
    """D14. The healthy start is as before."""
    rungs.publish(ME)
    made = _starts(rungs, monkeypatch)
    assert await _ask(rungs, 5) == [1] * 5 and len(made) == 1


@pytest.mark.parametrize('outcome', ['refused', 'cancelled'])
async def test_a_start_that_ends_for_its_own_caller_alone_is_not_passed_on(rungs, monkeypatch, outcome):
    """D14. The first call is refused or cancelled; the second starts the engine, and the others attach."""
    rungs.publish(ME)
    made = _starts(rungs, monkeypatch, outcome)
    answers = await _ask(rungs, 4)
    assert answers[1:] == [1] * 3 and isinstance(answers[0], (TaskPermissionDenied, asyncio.CancelledError))
    assert len(made) == 2


async def test_a_start_lost_to_an_unpublish_is_not_passed_on(rungs, monkeypatch):
    """D14. The copy was withdrawn while it started: each waiting call looks again and the team answers."""
    rungs.publish(ME)
    rungs.publish(TEAM, 7)
    _withdraw_at(monkeypatch, rungs, 'starting')
    assert await _ask(rungs, 3) == [7] * 3


async def test_a_waiting_call_starts_the_newer_version_it_read(rungs, monkeypatch):
    """D13, D14. Versions 1 and 2 both fail: each is started once, whatever the order of the calls waiting."""
    rungs.publish(ME)
    made = _starts(rungs, monkeypatch, 'fails', 'fails')
    first = [asyncio.ensure_future(_call(rungs)) for _ in range(2)]
    while not made:
        # A call that ends before it starts an engine says why, instead of leaving this waiting for ever
        assert not any(call.done() for call in first), await asyncio.gather(*first, return_exceptions=True)
        await asyncio.sleep(0)
    rungs.publish(ME, 2, pipeline=_pipeline(extra=_PROMPT_2))
    second = [asyncio.ensure_future(_call(rungs)) for _ in range(2)]
    late = asyncio.ensure_future(_call(rungs, name=f'{ADDRESS}:2'))
    errors = await asyncio.gather(*first, *second, late, return_exceptions=True)
    assert all(isinstance(e, TaskError) and 'failed to start' in str(e) for e in errors), errors
    assert len(made) == 2 and made[0].engine_key != made[1].engine_key


async def test_a_waiting_call_hears_of_the_failures_it_waited_through_and_no_other():
    """D13, D14. Both versions fail, each once; a call that joins after a failure is not told of it."""
    starts = sharing.EngineRegistry()
    heard, joined = [], []

    async def call(name, version, outcome=None):
        joined.append(name)
        async with starts.control_start_lock('run', version) as (gate, failed):
            heard.append((name, str(failed) if failed else None))
            if failed is None and outcome:
                # The start takes long enough for the next call to join behind it
                late = asyncio.ensure_future(call(f'late-{version}', version)) if version == 1 else None
                while late is not None and f'late-{version}' not in joined:
                    await asyncio.sleep(0)
                gate.note_failure(version, TaskError(TaskError.STOPPED, outcome))
                calls.append(late)
                after = asyncio.ensure_future(call(f'after-{version}', version))
                while f'after-{version}' not in joined:
                    await asyncio.sleep(0)
                calls.append(after)

    calls = [asyncio.ensure_future(call('first', 1, 'v1 failed')), asyncio.ensure_future(call('newer', 2, 'v2 failed'))]
    for _ in range(50):
        await asyncio.sleep(0)
    await asyncio.gather(*[c for c in calls if c is not None])
    assert dict(heard) == {
        'first': None,
        'newer': None,
        'late-1': 'v1 failed',  # it waited through version 2's failure as well
        'after-1': None,
        'after-2': None,
    }
    assert not starts._control_starts


async def test_requests_waking_a_run_whose_start_fails_start_one_engine(rungs, monkeypatch):
    """D13. The run's engine stopped on its timer. The requests behind the first get its engine, and its end from it."""
    from ai.modules.task.types import EngineState

    rungs.publish(ME)
    await _call(rungs)
    mine = rungs.control('me')
    mine.task.state, mine.task.dormant_reason = EngineState.STOPPED, 'ttl'
    rungs.ts._drop_engine(mine.task)
    made = _starts(rungs, monkeypatch, 'raises')
    answers = await asyncio.gather(*[rungs.ts.ensure_engine(mine) for _ in range(4)], return_exceptions=True)
    assert str(answers[0]) == '[Errno 2] no launcher' and answers[1:] == made * 3
    assert made[0].state is EngineState.FAILED


# =============================================================================
# A REFUSAL OF PARAMETERS SAYS WHICH COPY REFUSED
# =============================================================================


@pytest.mark.parametrize('door', ['submit', 'open', 'process'])
@pytest.mark.parametrize(
    ('audience', 'place'),
    [(ME, '@me, version 4'), (TEAM, '@team team-1, version 4'), (PUBLIC, '@public, version 4')],
)
async def test_a_parameter_refusal_names_the_place_and_version_that_answered(rungs, audience, place, door):
    """D15, D16. Before: the same sentence from the test run and from every published copy."""
    rungs.publish(audience, 4)
    with pytest.raises(TaskError) as refused:
        await _call(rungs, door, params={'mood': 'x', 'tone': 'y'})
    assert str(refused.value) == f"params rejected on '{ADDRESS}' ({place}): mood, tone"
    assert refused.value.code == TaskError.PARAM_REJECTED
    assert [error['name'] for error in refused.value.errors] == ['mood', 'tone']


async def test_the_callers_test_run_is_asked_first_and_its_refusal_ends_the_call(rungs):
    """D15, D16. The published copy takes the parameter; the test run in front of it does not, and says so."""
    takes = _pipeline(instructions=['v1'], parameters={'instructions': {'target': 'prompt_1.instructions'}})
    rungs.publish(ME, pipeline=takes)
    await sharing._start(rungs.ts, _pipeline())
    with pytest.raises(TaskError) as refused:
        await _call(rungs, params={'instructions': 'x'})
    assert str(refused.value) == f"params rejected on '{ADDRESS}' (@spec): instructions"


# ---- The model's cases, replayed on the code ---------------------------------


@pytest.mark.parametrize('door', ['submit', 'open'])
async def test_no_change_at_any_wait_of_a_call_breaks_the_order(
    catalog, engines, deployments, ticking, monkeypatch, door
):
    """
    D14: D1, D2, D3, D7 and D9 for every pair of publisher changes at every pair of waits of one call.

    The same cases the TLA+ model of this rule tries (one call by name, the rungs @me, @team and @public, a
    publisher who publishes, promotes and unpublishes in two steps while the call runs, and another call of the
    caller that moves the @me run to a new version), on the real resolver and the real doors. Each case says which
    rungs served the source for the whole call and since its last look began.
    """
    from ai.modules.task import task_server as task_server_module
    from ai.modules.task.task_engine import TaskEngine

    real_pins, real_start = task_server_module.resolve_pins, TaskEngine.start_task
    real_artifact, real_wait = deployments.deployments_artifact, TaskEngine.wait_for_running
    case: dict = {}

    def note_rungs():
        """The rung of every run there is, kept for the one the call answers from."""
        case['rungs'].update({c.control_id: f'@{c.rung}' for c in case['world'].ts._task_control.values()})

    async def wait_point():
        """One wait of the call: the changes due at it happen now."""
        if case['other']:
            return
        case['waits'] += 1
        note_rungs()
        for change in [c for at, c in case['plan'] if at == case['waits']]:
            await change()

    async def pins(*args, **kwargs):
        await wait_point()
        answer = await real_pins(*args, **kwargs)
        await wait_point()
        return answer

    async def artifact(*args):
        answer = await real_artifact(*args)
        await wait_point()
        return answer

    async def start(self):
        await wait_point()
        if self._stop_reason is not None:
            raise RuntimeError('the task was stopped before it started')
        await real_start(self)

    async def running(self, **kwargs):
        # An engine this call has seen running is not waited for again (TaskEngine.wait_for_running returns at once)
        if self not in case['seen']:
            await wait_point()
            case['seen'].append(self)
        if self._stop_reason is not None:
            raise TaskError(TaskError.STOPPED, 'Task was stopped')
        return await real_wait(self, **kwargs)

    async def send(self, request, **_):
        if not self.is_live:
            raise RuntimeError('Task is terminating, cannot process data requests')
        # What a dropped run kept on the engine is let go of in the background, maybe while the call runs: that is no
        # request of the call
        if request['arguments'].get('subcommand') != 'release':
            note_rungs()
            case['sent'].append(self)
        return {'body': {'pipeId': 1, 'traceId': '1.1.1'}}

    monkeypatch.setattr(task_server_module, 'resolve_pins', pins)
    monkeypatch.setattr(deployments, 'deployments_artifact', artifact)
    monkeypatch.setattr(TaskEngine, 'start_task', start)
    monkeypatch.setattr(TaskEngine, 'wait_for_running', running)
    monkeypatch.setattr(TaskEngine, '_send_data', send)

    async def play(setup, changes, waits):
        """One case; the waits it had and what broke, if anything."""
        deployments.deployments.clear(), deployments.publics.clear()
        world = _Rungs(deployments)
        now = dict.fromkeys((ME, TEAM, PUBLIC))
        case.update(waits=0, plan=[], sent=[], other=False, world=world, now=now, rungs={}, seen=[])
        whole, since, out = dict.fromkeys(now, True), {}, set()

        def note(audience, version):
            now[audience] = version
            if version not in (1, 3):
                whole[audience] = since[audience] = False
            if version:
                out.discard(audience)

        def change(step, audience, version):
            async def act():
                if step == 'publish':
                    world.publish(audience, version, source=version != 2)
                    note(audience, version)
                elif step == 'row':
                    world.remove_row(audience)
                    note(audience, None)
                elif step == 'other':
                    # Another call takes the run to a version on another engine, unless this one is moving it now
                    world.publish(audience, version, pipeline=_pipeline(extra=_PROMPT_2))
                    note(audience, version)
                    if not world.ts._engines._control_starts:
                        case['other'] = True
                        await resolve(_caller(), ADDRESS, 'task.data')
                        case['other'] = False
                elif now[audience] is None:
                    await world.release(audience)
                    out.add(audience)

            return act

        for audience, version in setup['rungs']:
            world.publish(audience, 1)
            note(audience, 1)
        if setup['live']:
            await _call(world)
        for audience, version in setup['rungs']:
            if version != 1:
                world.publish(audience, version, source=version != 2)
            note(audience, version)
        for audience in now:
            whole[audience] = now[audience] in (1, 3)

        resolve, out_then = world.ts.resolve_target, set()

        async def look(*args, **kwargs):
            since.update({a: now[a] in (1, 3) for a in now})
            out_then.clear()
            out_then.update(out)
            case['looks'] += 1
            return await resolve(*args, **kwargs)

        world.ts.resolve_target = look
        case.update(waits=0, sent=[], seen=[], looks=0, plan=[(at, change(*c)) for at, c in zip(waits, changes)])
        try:
            body, refused = await _call(world, door), None
        except RuntimeError as e:
            body, refused = None, e
        used = case['waits']

        broken = []
        order = [ME, TEAM, PUBLIC]
        if refused is not None:
            if any(whole.values()):
                broken.append(f'D1 refused: {refused}')
            if case['sent']:
                broken.append('D6 refused after it was sent')
        else:
            rung = case['rungs'][body['token' if door == 'submit' else 'controlId']]
            answered = next(a for a in order if RUNG_OF[a] == rung)
            if any(since[a] for a in order[: order.index(answered)]):
                broken.append(f'D2 {answered} answered before an earlier rung')
            if answered in out_then and answered in out:
                broken.append(f'D3 {answered} answered after it was withdrawn')
            if len(case['sent']) != 1:
                broken.append('D6 sent twice')
        if case['looks'] > 5:
            broken.append('D7 too many looks')
        if [c for c in world.ts._task_control.values() if c.inflight]:
            broken.append('D9 a request left open')

        # What was still to come happens now, so nothing of one case is left half done: after the checks, since the
        # call is over and none of it is part of what the call met
        for at, act in case['plan']:
            if at > used:
                await act()
        return used, broken

    setups = [
        {'rungs': rungs_of, 'live': live}
        for rungs_of in (
            [(ME, 1), (TEAM, 1)],
            [(ME, 2), (TEAM, 1)],
            [(ME, 3), (TEAM, 1), (PUBLIC, 1)],
            [(TEAM, 1), (PUBLIC, 1)],
            [(ME, 1)],
        )
        for live in (True, False)
    ]
    pairs = [(('row', a, None), ('release', a, None)) for a in (ME, TEAM)]
    pairs += [(('publish', ME, v), ('publish', ME, w)) for v in (1, 2, 3) for w in (1, 2, 3) if v != w]
    pairs += [(('publish', TEAM, 2), ('publish', ME, v)) for v in (1, 2)]
    pairs += [(('other', ME, 3), second) for second in (('publish', ME, 2), ('row', ME, None), ('publish', TEAM, 2))]
    played, failures = 0, []
    for setup in setups:
        for changes in pairs:
            first = 1
            while True:
                second = first
                while True:
                    used, broken = await play(setup, changes, (first, second))
                    played += 1
                    failures += [(setup, changes, (first, second), b) for b in broken]
                    if second > used:
                        break
                    second += 1
                if first > used:
                    break
                first += 1
    assert not failures, f'{len(failures)} of {played} cases, the first: {failures[0]}'
    assert played > 500
