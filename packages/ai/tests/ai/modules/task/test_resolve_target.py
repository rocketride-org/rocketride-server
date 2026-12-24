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

import pytest

from ai.modules.task.address import (
    TEAM_OPTION_RETIRED,
    Address,
    Target,
    format_target,
    parse_target,
    refuse_team_option,
)
from ai.modules.task.task_control import RESOLVE_ATTACH, RESOLVE_READ, RESOLVE_START, DeploymentRef
from ai.modules.task.types import TaskError, TaskPermissionDenied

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
        ('@spec/acme.docBrain', '@spec is retired: a pipeline you send runs under @me; write @me/<address>'),
        ('@SPEC/acme.docBrain:1', '@spec is retired'),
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
    """Every rung but @public has a live control; each root answers with its own and nothing else.

    The caller's sent pipeline is their control on @me: the bare name and ``@me/`` reach it.
    """
    ts = _server()
    sent = _control(ts, run_kind='dev')
    team = _control(ts, run_kind='deploy', owner_kind='team', team_id='team-1')
    caller = _account()
    address = sent.address

    assert await _attach(ts, address, caller) is sent
    assert await _attach(ts, f'@me/{address}', caller) is sent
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
        await _attach(ts, '@me/acme.docBrain.other', _account())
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


@pytest.mark.parametrize('args', [[], ['--isolated']], ids=['sent', 'isolated'])
async def test_a_scoped_keys_name_call_reaches_its_users_sent_run(catalog, engines, deployments, args):
    """A scoped (machine) key is no exemption: its name call reaches its user's sent or isolated run on @me."""
    ts = sharing._server()
    sent = await sharing._start(ts, _pipeline(), user='user-a', args=args)

    resolved = await _resolve(ts, ADDRESS, _caller('user-a', endpoints=[ADDRESS]), 'task.data')

    assert resolved is sent and resolved.isolated == bool(args)


async def test_a_scoped_keys_endpoints_still_hold_at_me(catalog, engines, deployments):
    """The key's endpoints scope is checked on @me as for any @me control: a sent run outside it is refused."""
    ts = sharing._server()
    await sharing._start(ts, _pipeline(), user='user-a')

    with pytest.raises(PermissionError, match='scope'):
        await _resolve(ts, ADDRESS, _caller('user-a', endpoints=['acme.otherPipe.*']), 'task.data')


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


def _rail(deployments, version, state='ready'):
    """Put ``version`` of acme.docBrain on the registry rail in ``state``, with its artifact."""
    deployments.states[('org-1', 'acme.docBrain', version)] = state
    deployments.artifacts[('org-1', 'acme.docBrain', version)] = _pipeline(instructions=[f'v{version}'])


async def test_the_published_version_is_an_ordinary_call(catalog, engines, deployments):
    """Plan 3.2: naming the rung's published version needs no more than a call; it runs on a control of its own."""
    deployments.deploy('=team/team-1', version=2)
    ts = _server()
    published = await _resolve(ts, ADDRESS, _team_reader(['task.data']), 'task.data')
    named = await _resolve(ts, f'{ADDRESS}:2', _team_reader(['task.data']), 'task.data')
    for target in (f'=team/team-1/{ADDRESS}:2', f'@Team-1/{ADDRESS}:2'):
        assert await _resolve(ts, target, _team_reader(['task.data']), 'task.data') is named, target
    assert (published.version, published.pinned, published.index_key) == (2, False, f'team.team-1.user-a.{ADDRESS}')
    assert named is not published
    assert (named.version, named.pinned, named.index_key) == (2, True, f'team.team-1.user-a.{ADDRESS}:2')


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


@pytest.mark.parametrize('status', ['seeding', 'failed'])
async def test_a_seeded_version_whose_files_were_not_all_stored_is_never_started_or_read_by_name(
    catalog, engines, deployments, monkeypatch, status
):
    """No rung serves it (build_incomplete), so a call naming it is refused as a failed version is."""
    deployments.deploy('=team/team-1', version=2)
    _rail(deployments, 1, 'ready')
    listed = deployments.deployments_versions

    async def with_build(org_id, project_id):
        entries = await listed(org_id, project_id)
        return [{**e, 'metadata': {'build': {'status': status}}} if e['version'] == 1 else e for e in entries]

    monkeypatch.setattr(deployments, 'deployments_versions', with_build)
    controller = _team_reader(['task.data', 'task.control'])
    ts = _server()
    for mode in (RESOLVE_START, RESOLVE_READ):
        with pytest.raises(TaskError) as excinfo:
            await ts.resolve_target(controller, f'{ADDRESS}:1', 'task.data', mode=mode)
        assert excinfo.value.code == TaskError.NOT_REGISTERED, mode
        assert f"is not complete (build '{status}')" in str(excinfo.value), mode
        assert excinfo.value.rungsTried == ['@team'], mode
    assert list(ts._task_control) == []
    # Its files all stored, the same call starts it
    monkeypatch.setattr(deployments, 'deployments_versions', listed)
    assert (await _resolve(ts, f'{ADDRESS}:1', controller, 'task.data')).version == 1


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
    """Plan 3.2: the ladder picks the publications' rung and pins the version there; a refusal there is final.

    The caller's sent pipeline, live on @me, is no version: the pinned call gets a control of its own.
    """
    deployments.deploy('=user/user-a', version=2, billing='team-1')
    _rail(deployments, 1, 'private')
    ts = _server()
    played = await sharing._start(ts, _pipeline(), user='user-a')
    pinned = await _resolve(ts, f'{ADDRESS}:1', _caller(), 'task.data')
    assert pinned is not played and pinned.index_key == f'me.user-a.user-a.{ADDRESS}:1'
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
    """A source-less ``:2`` on the rung's published version: version 1's two live sources never answer it, and
    version 2 starts on a control of its own beside them. (A live run of version 1 under the address is repointed
    by a call that names no version: the repoint cases below.)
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

    control = await _resolve(ts, 'acme.docBrain:2', reader, 'task.data')
    assert (control.version, control.pinned, control.address) == (2, True, ADDRESS)
    assert all(c.version == 1 and c.live for c in old) and control not in old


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
    """A ``:1`` call that read version 1 as published, the rung promoted before it walked: version 1 answers.

    On a control of version 1's own; the run that named no version is not moved by this call either.
    """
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
    assert answered is not control and (answered.version, answered.pinned) == (1, True)
    assert _instructions(answered) == ['v1']
    assert control.version == 1 and _instructions(control) == ['v1']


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
    """``:2`` on the published version means its default source, on a control of version 2's own: the live runs that
    named no version never answer it, and stay as they are.
    """
    deployments.deploy('=team/team-1', version=2)
    ts = _server()
    live = _live_team_sources(ts, 'webhook_1', 'prompt_1')
    reader = _team_reader(['task.data'])

    # A read describes version 2's default and runs nothing
    for target in ('acme.docBrain:2', '@Team-1/acme.docBrain:2'):
        resolution = await ts.resolve_target(reader, target, 'task.data', mode=RESOLVE_READ)
        assert resolution.control is None and resolution.artifact.get('source') == 'webhook_1', target

    # A start runs it on the version's own control, which every verb then answers with
    started = await _resolve(ts, 'acme.docBrain:2', reader, 'task.data')
    assert (started.source, started.version, started.pinned) == ('webhook_1', 2, True)
    assert started not in live.values()
    for target in ('acme.docBrain:2', '@Team-1/acme.docBrain:2'):
        for mode in (RESOLVE_READ, RESOLVE_START, RESOLVE_ATTACH):
            assert await _answer(ts, target, reader, mode) is started, (target, mode)
    assert all(not c.pinned and c.version == 2 for c in live.values())

    # A source named beside the version is that source of the version: prompt_1 runs none yet
    assert await _answer(ts, 'acme.docBrain.prompt_1:2', reader, RESOLVE_ATTACH) == TaskError.NOT_REGISTERED


async def test_a_named_version_means_its_default_source_beside_another_sources_run_of_it(catalog, engines, deployments):
    """Version 2's default is webhook_1 and only webhook_2 runs version 2: ``:2`` still means webhook_1 on every
    verb, and webhook_2's run is reached by naming it.
    """
    deployments.deploy('=team/team-1', version=2, pipeline=_two_webhooks('webhook_1', 'v2'))
    ts = _server()
    reader = _team_reader(['task.data'])
    other = await _resolve(ts, 'acme.docBrain.webhook_2:2', reader, 'task.data')
    assert (other.source, other.version, other.pinned) == ('webhook_2', 2, True)

    # Before the default runs: an attach finds no run of it, and a read describes it without running it
    assert await _answer(ts, 'acme.docBrain:2', reader, RESOLVE_ATTACH) == TaskError.NOT_REGISTERED
    resolution = await ts.resolve_target(reader, 'acme.docBrain:2', 'task.data', mode=RESOLVE_READ)
    assert resolution.control is None and resolution.artifact.get('source') == 'webhook_1'

    # A start runs the default on a control of its own, which every verb then answers with
    started = await _resolve(ts, 'acme.docBrain:2', reader, 'task.data')
    assert (started.source, started.version, started.pinned) == ('webhook_1', 2, True)
    assert started is not other
    for mode in (RESOLVE_READ, RESOLVE_START, RESOLVE_ATTACH):
        assert await _answer(ts, 'acme.docBrain:2', reader, mode) is started, mode
        assert await _answer(ts, 'acme.docBrain.webhook_2:2', reader, mode) is other, mode


async def test_a_named_version_with_two_sources_running_answers_with_its_default(catalog, engines, deployments):
    """Both sources of version 2 run on controls of their own: ``:2`` is the default's, never ambiguous."""
    deployments.deploy('=team/team-1', version=2, pipeline=_two_webhooks('webhook_1', 'v2'))
    ts = _server()
    reader = _team_reader(['task.data'])
    other = await _resolve(ts, 'acme.docBrain.webhook_2:2', reader, 'task.data')
    default = await _resolve(ts, 'acme.docBrain.webhook_1:2', reader, 'task.data')
    assert (default.source, other.source) == ('webhook_1', 'webhook_2')

    for mode in (RESOLVE_READ, RESOLVE_START, RESOLVE_ATTACH):
        assert await _answer(ts, 'acme.docBrain:2', reader, mode) is default, mode
        assert await _answer(ts, 'acme.docBrain.webhook_2:2', reader, mode) is other, mode


async def test_a_named_version_with_no_default_and_two_sources_running_needs_a_source(catalog, engines, deployments):
    """Version 2 declares no default and both its sources run: ``:2`` asks for one; one running answers alone."""
    pipeline = _two_webhooks('webhook_1', 'v2')
    del pipeline['source']
    for component in pipeline['components']:
        if component['provider'] == 'rocketride.webhook':
            component['config']['mode'] = 'Source'
    deployments.deploy('=team/team-1', version=2, pipeline=pipeline)
    ts = _server()
    reader = _team_reader(['task.data'])

    other = await _resolve(ts, 'acme.docBrain.webhook_2:2', reader, 'task.data')
    for mode in (RESOLVE_READ, RESOLVE_START, RESOLVE_ATTACH):
        assert await _answer(ts, 'acme.docBrain:2', reader, mode) is other, mode

    first = await _resolve(ts, 'acme.docBrain.webhook_1:2', reader, 'task.data')
    for mode in (RESOLVE_READ, RESOLVE_START, RESOLVE_ATTACH):
        with pytest.raises(TaskError) as excinfo:
            await ts.resolve_target(reader, 'acme.docBrain:2', 'task.data', mode=mode)
        assert excinfo.value.code == TaskError.SOURCE_REQUIRED, mode
        assert excinfo.value.sources == ['webhook_1', 'webhook_2'], mode
    assert await _answer(ts, 'acme.docBrain.webhook_1:2', reader, RESOLVE_START) is first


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
    """``:2`` read version 2 as published, then the rung moved on: version 2's default still answers every verb,
    on the version's own control, and the runs that named no version are never it.
    """
    ts = _server()
    live = _live_team_sources(ts, 'webhook_1', 'prompt_1')
    reader = _team_reader(['task.data'])
    arm = _promoted_after_the_version_is_read(monkeypatch, deployments, change)

    arm()
    started = await _resolve(ts, 'acme.docBrain:2', reader, 'task.data')
    assert (started.source, started.version, started.pinned) == ('webhook_1', 2, True)
    for target in ('acme.docBrain:2', '@Team-1/acme.docBrain:2'):
        for mode in (RESOLVE_READ, RESOLVE_START, RESOLVE_ATTACH):
            arm()
            assert await _answer(ts, target, reader, mode) is started, (target, mode)
    assert started not in live.values()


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

    # A named source is that source of version 2: the run that named no version is not it
    arm()
    assert await _answer(ts, 'acme.docBrain.prompt_1:2', controller, RESOLVE_ATTACH) == TaskError.NOT_REGISTERED
    assert live['prompt_1'].version == 2 and not live['prompt_1'].pinned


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


@pytest.mark.parametrize('retired', ['tk_0123456789abcdef0123456789abcdef', 'pk_0123456789abcdef0123456789abcdef'])
def test_retired_task_tokens_refused_with_migration_hint_and_no_echo(retired):
    """Retired tk_/pk_ tokens get TASK_INVALID_ARGUMENT with migration guidance and never echo the raw token."""
    from ai.modules.task.address import parse_address, parse_target

    for fn in (parse_address, parse_target):
        with pytest.raises(TaskError) as excinfo:
            fn(retired)
        msg = str(excinfo.value)
        assert excinfo.value.code == TaskError.INVALID_ARGUMENT
        assert retired not in msg and 'retired' in msg.lower() and 'rr_' in msg and '=control/' in msg

    with pytest.raises(TaskError) as excinfo:
        _server().control_by_id(retired, _caller())
    msg = str(excinfo.value)
    assert excinfo.value.code == TaskError.INVALID_ARGUMENT
    assert retired not in msg and 'retired' in msg.lower() and 'rr_' in msg

    # Dotted addresses whose developer id starts with tk_/pk_ still parse normally
    parsed = parse_target('tk_org.my_pipe.webhook_1')
    assert parsed.address == ('tk_org', 'my_pipe', 'webhook_1')


# =============================================================================
# MODELESS RAIL-SERVED SOURCES IN _published_default, _start_from_pin & start_task
# =============================================================================


def _modeless_node(provider: str, *, mode_declared: bool = False) -> dict:
    """A resolved rail-served source node entry as ``node_store`` returns it."""
    props = ['type', 'mode'] if mode_declared else ['type']
    schema_props = [{'name': 'type'}, {'name': 'mode'}] if mode_declared else [{'name': 'type'}]
    return {
        'sha256': f'sha-{provider}-{"mode" if mode_declared else "modeless"}',
        'module': provider.replace('.', '__'),
        'entry': {},
        'definition': {'classType': ['source'], 'properties': props},
        'schema': {'properties': schema_props},
    }


async def test_published_default_resolves_modeless_rail_served_node_via_node_store(engines, deployments, monkeypatch):
    """A published artifact whose only source is a modeless rail-served node gets its default from node_store."""
    from ai.account.pipe_deploy import resolve_pins
    from ai.modules.task import task_server as task_server_module

    pipeline = {
        'schema': 2,
        'project_id': 'docBrain',
        'components': [{'id': 'rail_src', 'provider': 'acme.rail_source', 'config': {'type': 'acme.rail_source'}}],
    }
    deployments.deploy('=team/team-1', version=1, pipeline=pipeline)
    reader = _team_reader(['task.data'])
    [pin] = (await resolve_pins('pipe', reader, 'acme.docBrain', rungs=('team',), teams=('team-1',))).pins

    calls = []

    async def fake_resolve(account_info, pipe, *, strict=True):
        calls.append((account_info, strict))
        return {'acme.rail_source': _modeless_node('acme.rail_source')} if account_info is reader else {}

    monkeypatch.setattr(task_server_module.node_store, 'resolve', fake_resolve)

    default = await _server()._published_default(pin, Address('acme', 'docBrain', None), account_info=reader)
    assert default == 'rail_src'
    assert calls == [(reader, False)]


async def test_published_default_caches_only_builtin_artifacts_and_not_rail_served_ones(
    engines, deployments, monkeypatch
):
    """Rail-served artifacts (even rocketride.* overrides) skip _default_sources; engine built-in ones cache."""
    import rocketlib

    from ai.account.pipe_deploy import resolve_pins
    from ai.modules.task import task_server as task_server_module

    caller_a = _caller('user-a')
    caller_b = _caller('user-b')

    custom_pipeline = {
        'schema': 2,
        'project_id': 'docBrain',
        'components': [
            {'id': 'custom_src', 'provider': 'acme.caller_source', 'config': {'type': 'acme.caller_source'}}
        ],
    }
    deployments.deploy('=team/team-1', version=1, pipeline=custom_pipeline)
    [pin_custom] = (await resolve_pins('pipe', caller_a, 'acme.docBrain', rungs=('team',), teams=('team-1',))).pins

    rail_platform_pipeline = {
        'schema': 2,
        'project_id': 'docBrain',
        'components': [
            {
                'id': 'plat_src',
                'provider': 'rocketride.seeded_modeless',
                'config': {'type': 'rocketride.seeded_modeless'},
            }
        ],
    }
    deployments.deploy('=team/team-1', version=2, pipeline=rail_platform_pipeline)
    [pin_rail_platform] = (
        await resolve_pins('pipe', caller_a, 'acme.docBrain', rungs=('team',), teams=('team-1',))
    ).pins

    builtin_pipeline = {
        'schema': 2,
        'project_id': 'docBrain',
        'components': [
            {
                'id': 'disc_src',
                'provider': 'rocketride.discord',
                'config': {'type': 'rocketride.discord'},
            }
        ],
    }
    deployments.deploy('=team/team-1', version=3, pipeline=builtin_pipeline)
    [pin_builtin] = (await resolve_pins('pipe', caller_a, 'acme.docBrain', rungs=('team',), teams=('team-1',))).pins

    orig_service_def = rocketlib.getServiceDefinition
    monkeypatch.setattr(
        rocketlib,
        'getServiceDefinition',
        lambda p: None if p in ('acme.caller_source', 'rocketride.seeded_modeless') else orig_service_def(p),
    )

    resolve_calls = []

    async def fake_resolve(account_info, pipe, *, strict=True):
        providers = {c.get('provider') for c in pipe.get('components') or [] if isinstance(c, dict)}
        resolve_calls.append((account_info.userId, tuple(sorted(providers))))
        if 'acme.caller_source' in providers:
            if account_info.userId == 'user-a':
                return {'acme.caller_source': _modeless_node('acme.caller_source', mode_declared=False)}
            return {'acme.caller_source': _modeless_node('acme.caller_source', mode_declared=True)}
        if 'rocketride.seeded_modeless' in providers:
            if account_info.userId == 'user-a':
                return {'rocketride.seeded_modeless': _modeless_node('rocketride.seeded_modeless', mode_declared=False)}
            return {'rocketride.seeded_modeless': _modeless_node('rocketride.seeded_modeless', mode_declared=True)}
        return {}

    monkeypatch.setattr(task_server_module.node_store, 'resolve', fake_resolve)
    ts = _server()

    # Non-platform rail-served artifact: NOT cached, so caller_a and caller_b each get their own answer
    custom_key = (pin_custom.deployment.org_id, pin_custom.deployment.project_id, pin_custom.version)
    assert (
        await ts._published_default(pin_custom, Address('acme', 'docBrain', None), account_info=caller_a)
        == 'custom_src'
    )
    assert custom_key not in task_server_module._default_sources
    assert await ts._published_default(pin_custom, Address('acme', 'docBrain', None), account_info=caller_b) is None
    assert custom_key not in task_server_module._default_sources

    # Rail-served platform-namespace artifact: NOT cached either (platform-org callers can override per user/team)
    rail_plat_key = (
        pin_rail_platform.deployment.org_id,
        pin_rail_platform.deployment.project_id,
        pin_rail_platform.version,
    )
    assert (
        await ts._published_default(pin_rail_platform, Address('acme', 'docBrain', None), account_info=caller_a)
        == 'plat_src'
    )
    assert rail_plat_key not in task_server_module._default_sources
    assert (
        await ts._published_default(pin_rail_platform, Address('acme', 'docBrain', None), account_info=caller_b) is None
    )
    assert rail_plat_key not in task_server_module._default_sources

    # Engine built-in artifact: cached on first call; second caller hits _default_sources without re-resolving
    builtin_key = (pin_builtin.deployment.org_id, pin_builtin.deployment.project_id, pin_builtin.version)
    assert (
        await ts._published_default(pin_builtin, Address('acme', 'docBrain', None), account_info=caller_a) == 'disc_src'
    )
    assert task_server_module._default_sources[builtin_key] == 'disc_src'
    builtin_calls_after_first = sum(1 for _, p in resolve_calls if 'rocketride.discord' in p)
    assert (
        await ts._published_default(pin_builtin, Address('acme', 'docBrain', None), account_info=caller_b) == 'disc_src'
    )
    assert sum(1 for _, p in resolve_calls if 'rocketride.discord' in p) == builtin_calls_after_first == 1


async def test_published_default_caches_a_marked_source_on_a_rail_served_artifact(engines, deployments, monkeypatch):
    """A component marked mode 'Source' wins for every caller: the artifact is read once and never sent to the rail."""
    import rocketlib

    from ai.account.pipe_deploy import resolve_pins
    from ai.modules.task import task_server as task_server_module

    pipeline = {
        'schema': 2,
        'project_id': 'docBrain',
        'components': [
            {
                'id': 'marked_src',
                'provider': 'acme.caller_source',
                'config': {'type': 'acme.caller_source', 'mode': 'Source'},
            },
            {'id': 'rail_src', 'provider': 'acme.rail_source', 'config': {'type': 'acme.rail_source'}},
        ],
    }
    deployments.deploy('=team/team-1', version=1, pipeline=pipeline)
    caller_a = _caller('user-a')
    caller_b = _caller('user-b')
    [pin] = (await resolve_pins('pipe', caller_a, 'acme.docBrain', rungs=('team',), teams=('team-1',))).pins

    orig_service_def = rocketlib.getServiceDefinition
    monkeypatch.setattr(
        rocketlib,
        'getServiceDefinition',
        lambda p: None if p in ('acme.caller_source', 'acme.rail_source') else orig_service_def(p),
    )
    resolve_calls = []

    async def fake_resolve(account_info, pipe, *, strict=True):
        resolve_calls.append(account_info.userId)
        return {'acme.rail_source': _modeless_node('acme.rail_source')}

    monkeypatch.setattr(task_server_module.node_store, 'resolve', fake_resolve)
    reads = _artifact_reads(monkeypatch, deployments)
    ts = _server()

    key = (pin.deployment.org_id, pin.deployment.project_id, pin.version)
    for caller in (caller_a, caller_b):
        assert await ts._published_default(pin, Address('acme', 'docBrain', None), account_info=caller) == 'marked_src'
    assert task_server_module._default_sources[key] == 'marked_src'
    assert len(reads) == 1
    assert resolve_calls == []


async def test_start_from_pin_source_required_lists_modeless_sources(engines, deployments, monkeypatch):
    """When _start_from_pin raises SOURCE_REQUIRED for an ambiguous artifact, sources includes modeless sources."""
    from ai.account.pipe_deploy import resolve_pins
    from ai.modules.task import task_server as task_server_module

    pipeline = {
        'schema': 2,
        'project_id': 'docBrain',
        'components': [
            {'id': 'disc_1', 'provider': 'rocketride.discord', 'config': {'type': 'rocketride.discord'}},
            {'id': 'rail_1', 'provider': 'acme.rail_source', 'config': {'type': 'acme.rail_source'}},
        ],
    }
    deployments.deploy('=team/team-1', version=1, pipeline=pipeline)
    reader = _team_reader(['task.data'])
    [pin] = (await resolve_pins('pipe', reader, 'acme.docBrain', rungs=('team',), teams=('team-1',))).pins

    async def fake_resolve(account_info, pipe, *, strict=True):
        return {'acme.rail_source': _modeless_node('acme.rail_source')}

    monkeypatch.setattr(task_server_module.node_store, 'resolve', fake_resolve)

    with pytest.raises(TaskError) as excinfo:
        await _server()._start_from_pin(pin, Address('acme', 'docBrain', None), reader, 'task.data')
    assert excinfo.value.code == TaskError.SOURCE_REQUIRED
    assert excinfo.value.sources == ['disc_1', 'rail_1']


async def test_start_task_implies_modeless_source_from_owners_resolved_nodes(catalog, engines, monkeypatch):
    """start_task resolves the owner's rail-served nodes via node_store to infer a modeless source."""
    from unittest.mock import MagicMock

    import rocketlib

    from ai.modules.task import task_server as task_server_module

    owner = _caller('user-a')
    other = _caller('user-b')

    def _rail_pipeline():
        return {
            'schema': 2,
            'project_id': 'docBrain',
            'components': [{'id': 'rail_src', 'provider': 'acme.rail_source', 'config': {'type': 'acme.rail_source'}}],
        }

    catalog_def = rocketlib.getServiceDefinition
    monkeypatch.setattr(
        rocketlib,
        'getServiceDefinition',
        lambda p: None if p == 'acme.rail_source' else catalog_def(p),
    )
    monkeypatch.setitem(sharing.DEFAULTS, 'acme.rail_source', {'type': 'acme.rail_source'})

    async def fake_resolve_kinds(account_info, pipe, *, strict=True, engine_rows=True):
        if account_info is owner:
            return {'acme.rail_source': _modeless_node('acme.rail_source')}, {}
        return {}, {}

    async def fake_requirement_files(node):
        return {}

    monkeypatch.setattr(task_server_module.node_store, 'resolve_kinds', fake_resolve_kinds)
    monkeypatch.setattr(task_server_module.node_store, 'requirement_files', fake_requirement_files)

    ts = _server()
    result = await ts.start_task(
        {'command': 'execute', 'arguments': {'pipeline': _rail_pipeline()}},
        MagicMock(),
        client_id='user-a',
        user_id='user-a',
        team_id='team-1',
        org_id='org-1',
        developer_id='acme',
        owner_account=owner,
    )
    control = ts._task_control[result['token']]
    assert control.source == 'rail_src'
    assert control.address == 'acme.docBrain.rail_src'

    with pytest.raises(ValueError, match='Pipeline has no source'):
        await ts.start_task(
            {'command': 'execute', 'arguments': {'pipeline': _rail_pipeline()}},
            MagicMock(),
            client_id='user-b',
            user_id='user-b',
            team_id='team-1',
            org_id='org-1',
            developer_id='acme',
            owner_account=other,
        )


# =============================================================================
# A BARE NAME GOES ON TO THE NEXT RUNG THAT SERVES IT
# =============================================================================

ME, TEAM, PUBLIC = '=user/user-a', '=team/team-1', '@public'


class _Ticking:
    """The ``time`` module with a ``monotonic`` of its own, which moves on every read."""

    def __init__(self) -> None:
        self._now = 1000.0

    def __getattr__(self, name):
        return getattr(time, name)

    def monotonic(self) -> float:
        self._now += 0.001
        return self._now


@pytest.fixture
def ticking(monkeypatch):
    """A fake monotonic clock, so no two steps of a call share an instant on any platform."""
    from ai.modules.task import task_control, task_engine, task_server
    from ai.modules.task.commands import engine_access

    clock = _Ticking()
    for module in (task_control, task_engine, task_server, engine_access):
        if hasattr(module, 'time'):
            monkeypatch.setattr(module, 'time', clock)


class _Rungs:
    """What each rung publishes, changed the way the publisher's commands change it, and what the engines were sent."""

    def __init__(self, deployments) -> None:
        self.deployments = deployments
        self.ts = sharing._server()
        self.sent = []

    def publish(self, audience, version=1, *, source=True, pipeline=None):
        """Publish ``version`` on ``audience`` (``pipeline``, else the default); with ``source=False`` it has no
        ``webhook_1``.
        """
        pipeline = pipeline or (_pipeline(instructions=[f'v{version}']) if source else _renamed_source(f'v{version}'))
        if audience == PUBLIC:
            self.deployments.publish(version=version)
            self.deployments.artifacts[('org-1', 'acme.docBrain', version)] = pipeline
        else:
            self.deployments.deploy(audience, version=version, pipeline=pipeline)

    async def unpublish(self, audience):
        """A remove: the publication goes, then its runs (``deploy_events.release_deployment_holds``)."""
        if audience == PUBLIC:
            self.deployments.publics.clear()
        else:
            self.deployments.deployments.pop(('org-1', audience, 'acme.docBrain'), None)
        await self.ts.release_deployment_holds(DeploymentRef('org-1', audience, 'acme.docBrain'))

    def control(self, rung):
        """The caller's registered run on ``rung``, or None."""
        return next((c for c in self.ts._task_control.values() if c.rung == rung), None)


@pytest.fixture
def rungs(catalog, engines, deployments, ticking, monkeypatch):
    """The rungs of one pipe, and engines that answer every request."""
    from ai.modules.task.task_engine import TaskEngine

    world = _Rungs(deployments)

    async def send(self, request, **_):
        arguments = request['arguments']
        world.sent.append(self)
        if arguments['subcommand'] == 'open':
            return {'body': {'pipeId': len(world.sent), 'traceId': f'1.1.{len(world.sent)}'}}
        return {'body': {'answer': 'ok'}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    return world


async def _call(world, door='submit', name=ADDRESS, params=None):
    """One request by ``name`` through ``door``: a submit, or a data frame that starts a binding."""
    from .commands.test_cmd_submit import _conn

    conn = _conn(world.ts, _caller())
    if door == 'submit':
        arguments = {'name': name, 'data': b'ping'}
        if params is not None:
            arguments['params'] = params
        return (await conn.on_rrext_submit(conn.build_request('rrext_submit', arguments=arguments)))['body']
    frame = {'token': name, 'subcommand': door, 'object': {'name': 'x'}, 'mimeType': 'text/plain'}
    if params is not None:
        frame['params'] = params
    if door == 'process':
        frame['data'] = b'ping'
    return (await conn.on_rrext_process(conn.build_request('rrext_process', arguments=frame)))['body']


def _after_each_read(monkeypatch, act, *, times=1):
    """Run ``act`` right after each of the next ``times`` reads of the publications (``times=None``: every read)."""
    from ai.modules.task import task_server as task_server_module

    real, count = task_server_module.resolve_pins, []

    async def wrapped(*args, **kwargs):
        pins = await real(*args, **kwargs)
        if times is None or len(count) < times:
            count.append(1)
            await act(pins)
        return pins

    monkeypatch.setattr(task_server_module, 'resolve_pins', wrapped)


def _nothing_left(world):
    """No open request, hold or start lock without a registered run behind it."""
    controls = list(world.ts._task_control.values())
    assert [c for c in controls if c.inflight] == []
    held = {key for engine in world.ts._engines.values() for key in engine.holds}
    assert held == {c.key for c in controls if c.task is not None and c.task.is_live}
    assert world.ts._engines.starting == frozenset() and not world.ts._engines._control_starts


@pytest.mark.parametrize('door', ['submit', 'open', 'process', 'tool'])
async def test_a_bare_name_whose_publication_is_removed_while_it_starts_is_answered_by_the_next_rung(
    rungs, monkeypatch, door
):
    """R02-C04-01-b1. @me is removed after the call read it: its start was refused "disabled or removed while it
    started", though the team served the name throughout. The call reads the rungs again and the team answers.
    """
    rungs.publish(ME)
    rungs.publish(TEAM, 7)

    async def removed(_pins):
        await rungs.unpublish(ME)

    _after_each_read(monkeypatch, removed)
    body = await _call(rungs, door)

    team = rungs.control('team')
    assert team is not None and team.version == 7 and rungs.control('me') is None
    if door == 'submit':
        assert (body['resolved'], body['team'], body['version'], body['token']) == (
            '@team',
            'team-1',
            7,
            team.control_id,
        )
    elif door != 'tool':
        assert body['controlId'] == team.control_id
    assert rungs.sent == [team.task]
    _nothing_left(rungs)


async def test_a_bare_name_whose_run_the_removal_has_not_reached_yet_is_answered_by_the_next_rung(rungs, monkeypatch):
    """R02-C04-01-b1. @me is removed, its run not ended yet: the call was told "stopped (unpublished)"."""
    from unittest.mock import AsyncMock

    rungs.publish(ME)
    rungs.publish(TEAM, 7)
    assert (await _call(rungs))['resolved'] == '@me'
    mine = rungs.control('me')
    rungs.sent.clear()
    with monkeypatch.context() as patch:
        # The removal's pass has not reached the run: only the stamp has landed
        patch.setattr(rungs.ts, 'remove_task', AsyncMock())
        await rungs.unpublish(ME)
    assert rungs.ts._task_control.get(mine.key) is mine

    body = await _call(rungs)
    assert (body['resolved'], body['version']) == ('@team', 7)
    assert rungs.ts._task_control.get(mine.key) is None and rungs.sent == [rungs.control('team').task]


@pytest.mark.parametrize('name', [f'@me/{ADDRESS}', f'{ADDRESS}:1'])
async def test_a_name_with_a_root_or_a_version_is_still_refused_when_its_publication_is_removed(
    rungs, monkeypatch, name
):
    """Only a bare name means the first rung that serves: a rooted name or a version is read once."""
    rungs.publish(ME)
    rungs.publish(TEAM, 1)

    async def removed(_pins):
        await rungs.unpublish(ME)

    _after_each_read(monkeypatch, removed)
    with pytest.raises(TaskError) as refused:
        await _call(rungs, name=name)
    assert (refused.value.code, refused.value.reason) == (TaskError.ENGINE_UNAVAILABLE, 'unpublished')
    assert rungs.control('team') is None and rungs.sent == []
    _nothing_left(rungs)


@pytest.mark.parametrize('reason', ['CONSENT_REVOKED_REASON', 'PUBLISHER_LEFT', 'CONST_DELETED_REASON'])
async def test_a_start_refused_for_another_reason_does_not_read_the_rungs_again(rungs, monkeypatch, reason):
    """A revoked consent, a publisher who left and a deleted team are answers to the caller, the team notwithstanding."""
    from ai.modules.task import task_server as task_server_module

    reason = getattr(task_server_module, reason)
    rungs.publish(ME)
    rungs.publish(TEAM, 7)
    monkeypatch.setattr(rungs.ts, '_spec_revoked', lambda control: reason)
    with pytest.raises(TaskError) as refused:
        await _call(rungs)
    assert (refused.value.code, refused.value.reason) == (TaskError.ENGINE_UNAVAILABLE, reason)
    assert rungs.control('team') is None and rungs.sent == []
    _nothing_left(rungs)


async def test_a_bare_name_walks_the_rungs_a_bounded_number_of_times(rungs, monkeypatch):
    """A publisher that removes and publishes again under every walk ends the call, not the server."""
    from ai.modules.task import task_server as task_server_module

    rungs.publish(ME)
    rungs.publish(TEAM, 7)
    looks = []
    candidates = rungs.ts._candidates

    async def counted(*args, **kwargs):
        looks.append(1)
        return await candidates(*args, **kwargs)

    async def flap(_pins):
        await rungs.unpublish(ME)
        rungs.publish(ME)

    monkeypatch.setattr(rungs.ts, '_candidates', counted)
    _after_each_read(monkeypatch, flap, times=None)
    with pytest.raises(TaskError) as refused:
        await _call(rungs)
    assert (refused.value.code, refused.value.reason) == (TaskError.ENGINE_UNAVAILABLE, 'unpublished')
    assert len(looks) == task_server_module.CONST_NAME_LOOKS and rungs.sent == []
    _nothing_left(rungs)


async def test_an_me_version_without_the_source_gives_way_to_the_next_rung(rungs):
    """R02-C03-05-b2. @me moved to a version whose source has another name, the caller's run of the old one still up:
    the call was refused "tried @me", though @public served it. A read and a start now go on to @public.
    """
    rungs.publish(ME)
    rungs.publish(TEAM, 7, source=False)
    rungs.publish(PUBLIC, 9)
    assert (await _call(rungs))['resolved'] == '@me'
    mine = rungs.control('me')
    rungs.publish(ME, 2, source=False)

    read = await rungs.ts.resolve_target(_caller(), ADDRESS, 'task.data', mode=RESOLVE_READ)
    assert (read.control, read.pin.rung, read.pin.version) == (None, 'public', 9)
    body = await _call(rungs)
    assert (body['resolved'], body['version'], body['converged']) == ('@public', 9, 'started')

    # The run passed over is left as it is, on its version
    assert mine.live and mine.version == 1 and rungs.ts._task_control.get(mine.key) is mine

    # A rooted @me/ name has no rung after @me
    for mode in (RESOLVE_READ, RESOLVE_START):
        with pytest.raises(TaskError) as refused:
            await rungs.ts.resolve_target(_caller(), f'@me/{ADDRESS}', 'task.data', mode=mode)
        assert (refused.value.code, refused.value.rungsTried) == (TaskError.NOT_REGISTERED, ['@me'])
    _nothing_left(rungs)


@pytest.mark.parametrize('door', ['submit', 'open', 'process', 'tool'])
async def test_a_rollback_after_the_call_read_the_promotion_is_answered_by_the_run(rungs, monkeypatch, door):
    """R02-C04-01-b2. The run is on version 1, the team promoted to 2, and rolled back to 1 after the call read 2:
    the call was refused "Version 1 ... still runs on the team rung". The run serves what the team publishes.
    """
    rungs.publish(TEAM, 1)
    await _call(rungs)
    mine = rungs.control('team')
    rungs.sent.clear()
    rungs.publish(TEAM, 2)

    async def rolled_back(pins):
        if pins.first is not None and pins.first.version == 2:
            rungs.publish(TEAM, 1)

    _after_each_read(monkeypatch, rolled_back)
    body = await _call(rungs, door)

    assert rungs.control('team') is mine and mine.version == 1 and list(rungs.ts._task_control) == [mine.key]
    if door == 'submit':
        assert (body['resolved'], body['version'], body['token']) == ('@team', 1, mine.control_id)
    assert rungs.sent == [mine.task]
    _nothing_left(rungs)


# =============================================================================
# A REFUSAL OF PARAMETERS SAYS WHICH COPY REFUSED
# =============================================================================


@pytest.mark.parametrize('door', ['submit', 'open', 'process'])
@pytest.mark.parametrize(
    ('audience', 'place'),
    [(ME, '@me, version 4'), (TEAM, '@team team-1, version 4'), (PUBLIC, '@public, version 4')],
)
async def test_a_parameter_refusal_names_the_place_and_version_that_answered(rungs, audience, place, door):
    """R03-C10-07-b2. Before: the same sentence from the caller's sent pipeline and from every published copy."""
    rungs.publish(audience, 4)
    with pytest.raises(TaskError) as refused:
        await _call(rungs, door, params={'mood': 'x', 'tone': 'y'})
    assert str(refused.value) == f"params rejected on '{ADDRESS}' ({place}): mood, tone"
    assert refused.value.code == TaskError.PARAM_REJECTED
    assert [error['name'] for error in refused.value.errors] == ['mood', 'tone']


@pytest.mark.parametrize('door', ['submit', 'open', 'process'])
async def test_a_parameter_refusal_by_the_callers_sent_pipeline_says_so(rungs, door):
    """R03-C10-07-b2. The published copy takes the parameter; the caller's sent pipeline, which answers the name on
    @me, does not. Its refusal named no copy, so it read as the publication's.
    """
    takes = _pipeline(instructions=['v1'], parameters={'instructions': 'prompt_1.instructions'})
    rungs.deployments.deploy(ME, version=1, pipeline=takes)
    await sharing._start(rungs.ts, _pipeline())
    with pytest.raises(TaskError) as refused:
        await _call(rungs, door, params={'instructions': 'x'})
    assert str(refused.value) == f"params rejected on '{ADDRESS}' (your sent pipeline on @me): instructions"
    assert refused.value.code == TaskError.PARAM_REJECTED


# =============================================================================
# THE END OF A MOVED RUN NAMES THE VERSION THAT ENDED
# =============================================================================

#: One node more than ``_pipeline``: a version with it runs on another engine
_PROMPT_2 = {
    'id': 'prompt_2',
    'provider': 'rocketride.prompt',
    'config': {},
    'input': [{'lane': 'questions', 'from': 'webhook_1'}],
}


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
    """R01-C11-03-b2. Before: the end of version 1's run, moved to another engine, named version 2."""
    from unittest.mock import AsyncMock

    from .test_restart_in_place import _task_listener
    from .test_task_lifecycle_events import _engine_says, _Writer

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

    # The run on version 2 ends by its own engine after the control has moved on: that end names version 2, in its
    # log too
    mine.version = 3
    await _engine_says(mine.task, 'end', reason='ttl')
    assert _versions_told(listener)[-1] == ('end', 2)
    assert [event['body']['version'] for event in writer.appended] == [2, 2]


async def test_the_end_after_a_move_on_the_same_engine_names_the_new_version(rungs):
    """R01-C11-03-b2. The run went on as version 2 (its listeners heard ``restart``), so version 2 is what ends."""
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


# =============================================================================
# AN ENGINE THAT FAILS TO START ANSWERS EVERY CALL WAITING ON THAT START
# =============================================================================


#: How an engine that was launched and never served a request ends, and what its start raises
ENDINGS = {
    'fails': (TaskError.STOPPED, 'The shared engine failed to start'),
    'exits': (TaskError.COMPLETED, 'Task has already completed'),
    'hangs': (TaskError.ENGINE_START_FAILED, 'did not confirm running'),
}


def _queued(monkeypatch):
    """
    Count the calls that come to a control's start lock. Returns ``until(n)``: it waits until ``n`` have come.

    A call counted is waiting on the lock (or holds it) when ``until`` returns: nothing awaits between the count and
    the lock's own wait.
    """
    from contextlib import asynccontextmanager

    from ai.modules.task.task_server import EngineRegistry

    real, came, changed = EngineRegistry.control_start_lock, [], asyncio.Event()

    @asynccontextmanager
    async def counted(self, key, *args, **kwargs):
        came.append(key)
        changed.set()
        async with real(self, key, *args, **kwargs) as held:
            yield held

    async def until(n):
        while len(came) < n:
            changed.clear()
            await changed.wait()

    monkeypatch.setattr(EngineRegistry, 'control_start_lock', counted)
    return until


def _starts(rungs, monkeypatch, *outcomes, hold=None):
    """
    What the next engine starts come to, in turn; a start after the last one succeeds. Returns the starts made.

    ``'fails'``: the engine ends before it runs. ``'exits'``: so, with exit code 0. ``'hangs'``: it never confirms
    running. ``'raises'``: it cannot be launched. ``'refused'``: the one caller is. ``'cancelled'``: the start is.
    Each start first awaits ``hold()`` (the test's own event: every call it waits for is queued), when given.
    """
    from ai.modules.task.task_engine import TaskEngine
    from ai.modules.task.types import EngineState

    real_start, real_wait, made, ends = TaskEngine.start_task, TaskEngine.wait_for_running, [], {}

    async def start(self):
        outcome = outcomes[len(made)] if len(made) < len(outcomes) else 'runs'
        made.append(self)
        if hold is not None:
            await hold()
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
    """R03-C04-03-b1. Before: each call in turn started the engine again and waited for it to fail again."""
    rungs.publish(ME)
    until = _queued(monkeypatch)
    made = _starts(rungs, monkeypatch, outcome, hold=lambda: until(5))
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
    """R03-C04-03-b1. The healthy start is as before."""
    rungs.publish(ME)
    until = _queued(monkeypatch)
    made = _starts(rungs, monkeypatch, hold=lambda: until(5))
    assert await _ask(rungs, 5) == [1] * 5 and len(made) == 1


@pytest.mark.parametrize('outcome', ['refused', 'cancelled'])
async def test_a_start_that_ends_for_its_own_caller_alone_is_not_passed_on(rungs, monkeypatch, outcome):
    """R03-C04-03-b1. The first call is refused or cancelled; the second starts the engine, and the others attach."""
    rungs.publish(ME)
    until = _queued(monkeypatch)
    made = _starts(rungs, monkeypatch, outcome, hold=lambda: until(4))
    answers = await _ask(rungs, 4)
    assert answers[1:] == [1] * 3 and isinstance(answers[0], (TaskPermissionDenied, asyncio.CancelledError))
    assert len(made) == 2


async def test_a_start_lost_to_an_unpublish_is_not_passed_on(rungs, monkeypatch):
    """R03-C04-03-b1. The copy was withdrawn while the calls waited: each walks the rungs again and the team answers."""
    rungs.publish(ME)
    rungs.publish(TEAM, 7)

    async def removed(_pins):
        await rungs.unpublish(ME)

    _after_each_read(monkeypatch, removed)
    assert await _ask(rungs, 3) == [7] * 3
    _nothing_left(rungs)


async def test_a_waiting_call_starts_the_newer_version_it_read(rungs, monkeypatch):
    """R03-C04-03-b1. Versions 1 and 2 both fail: each is started once, whatever the order of the calls waiting."""
    rungs.publish(ME)
    until, second = _queued(monkeypatch), []

    async def hold():
        if second:
            return
        # Version 1's start: both its calls wait on it, then version 2 is published and two calls read it
        await until(2)
        rungs.publish(ME, 2, pipeline=_pipeline(extra=_PROMPT_2))
        second.extend(asyncio.ensure_future(_call(rungs)) for _ in range(2))
        await until(4)

    made = _starts(rungs, monkeypatch, 'fails', 'fails', hold=hold)
    first = [asyncio.ensure_future(_call(rungs)) for _ in range(2)]
    errors = await asyncio.gather(*first, return_exceptions=True)
    errors += await asyncio.gather(*second, return_exceptions=True)
    assert all(isinstance(e, TaskError) and 'failed to start' in str(e) for e in errors), errors
    assert len(made) == 2 and made[0].engine_key != made[1].engine_key


async def test_a_waiting_call_hears_of_the_failures_it_waited_through_and_no_other():
    """R03-C04-03-b1. A call hears of the failure of its own version only, and only of one it waited through."""
    from ai.modules.task.task_server import EngineRegistry

    starts, heard = EngineRegistry(), {}

    async def call(name, version, queued):
        queued.set()
        # No await between the event and the lock's own wait: the call is queued when its event is seen
        async with starts.control_start_lock('run', version) as (_gate, failed):
            heard[name] = str(failed) if failed else None

    async with starts.control_start_lock('run', 1) as (gate, failed):
        assert failed is None
        events = {name: asyncio.Event() for name in ('same', 'other')}
        waiting = [
            asyncio.ensure_future(call('same', 1, events['same'])),
            asyncio.ensure_future(call('other', 2, events['other'])),
        ]
        for event in events.values():
            await event.wait()
        gate.note_failure(1, TaskError(TaskError.STOPPED, 'v1 failed'))
    await asyncio.gather(*waiting)
    after = asyncio.Event()
    await call('after', 1, after)
    assert heard == {'same': 'v1 failed', 'other': None, 'after': None}
    assert not starts._control_starts


# =============================================================================
# A MOVE IS RECORDED IN THE RUN'S LOG
# =============================================================================


class _Log:
    """An open run log that keeps its ``restart`` markers."""

    def __init__(self, *, live=True, fails=False):
        self.is_live, self.is_opening, self.fails, self.last_seq, self.markers = live, False, fails, 7, []

    def append_restart(self, **fields):
        if self.fails:
            raise OSError('disk full')
        self.markers.append(fields)


def _moved_by(mine, user='user-a', old=1, new=2):
    return {'user': user, 'controlId': mine.key, 'fromVersion': old, 'toVersion': new}


async def _on_version_1(rungs):
    """The caller's @me run of version 1, and version 2 published since."""
    rungs.publish(ME)
    await _call(rungs)
    mine = rungs.control('me')
    rungs.publish(ME, 2)
    rungs.sent.clear()
    return mine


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
    """R01-C11-03-b1. Before: one debug line, which the default log level drops, and nothing in the run's log."""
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
    assert asked == [(mine.owner, mine.project_id, mine.source, mine.run_kind, None)]


async def test_a_rollback_and_a_run_already_moved_leave_no_record(rungs, monkeypatch):
    """R01-C11-03-b1. One move, one record: none for a rollback met on the way, none for the calls that come after."""
    from ai.modules.task import task_server as task_server_module

    mine = await _on_version_1(rungs)
    log = _Log()
    monkeypatch.setattr(task_server_module, 'live_writer', lambda *stream: log)

    async def rolled_back(pins):
        if pins.first is not None and pins.first.version == 2:
            rungs.publish(ME, 1)

    with monkeypatch.context() as patched:
        _after_each_read(patched, rolled_back)
        await _call(rungs)
    assert mine.version == 1 and log.markers == [] and mine.unlogged_moves == []
    rungs.publish(ME, 2)
    await asyncio.gather(_call(rungs), _call(rungs), _call(rungs))
    assert log.markers == [_moved_by(mine)]


async def test_a_move_made_while_the_log_is_closed_is_recorded_when_it_opens(rungs, server_log):
    """R01-C11-03-b1. The log is closed: the record waits on the run, and goes into the next log, once."""
    mine = await _on_version_1(rungs)
    await _call(rungs)
    assert mine.unlogged_moves == [_moved_by(mine)]
    engine, log = mine.task, _Log()
    engine._run_logs[mine.key] = log
    assert await engine._run_log_for(mine.key) is log and await engine._run_log_for(mine.key) is log
    assert log.markers == [_moved_by(mine)] and mine.unlogged_moves == [] and server_log == []


async def test_a_record_the_log_refuses_is_said_in_the_server_log_and_fails_no_call(rungs, monkeypatch, server_log):
    """R01-C11-03-b1. The log refuses the write: the server log has who moved which run, and between which versions."""
    from ai.modules.task import task_server as task_server_module

    mine = await _on_version_1(rungs)
    monkeypatch.setattr(task_server_module, 'live_writer', lambda *stream: _Log(fails=True))
    assert (await _call(rungs))['version'] == 2
    assert len(server_log) == 1 and mine.key in server_log[0] and mine.unlogged_moves == []
    assert 'from version 1 to version 2 by user-a: disk full' in server_log[0]


async def test_a_record_waits_past_a_launch_that_could_not_open_the_log(rungs, server_log):
    """R01-C11-03-b1. One launch runs unlogged; the next one opens the log, and the marker goes into it."""
    mine = await _on_version_1(rungs)
    engine = mine.task
    engine._run_log_failed.add(mine.key)
    await _call(rungs)
    assert await engine._run_log_for(mine.key) is None and mine.unlogged_moves == [_moved_by(mine)]
    engine._run_log_failed.clear()
    engine._run_logs[mine.key] = log = _Log()
    await engine._run_log_for(mine.key)
    assert log.markers == [_moved_by(mine)] and server_log == []


async def test_a_record_whose_run_ends_first_is_said_in_the_server_log(rungs, server_log):
    """R01-C11-03-b1. The run ends before its log opens again."""
    await _on_version_1(rungs)
    await _call(rungs)
    await rungs.unpublish(ME)
    assert len(server_log) == 1 and 'from version 1 to version 2 by user-a' in server_log[0]


async def test_a_move_whose_run_is_removed_while_its_old_engine_stops_is_recorded(rungs, monkeypatch):
    """R01-C11-03-b1. The record is written before the swap awaits, while the old engine's log is still open."""
    from ai.modules.task import task_server as task_server_module
    from ai.modules.task.task_engine import TaskEngine

    rungs.publish(ME)
    await _call(rungs)
    mine, log, stop = rungs.control('me'), _Log(), TaskEngine.stop_task
    monkeypatch.setattr(task_server_module, 'live_writer', lambda *stream: log)
    rungs.publish(ME, 2, pipeline=_pipeline(extra=_PROMPT_2))

    async def stopping(self, reason='user', graceful=False):
        await stop(self, reason, graceful=graceful)
        log.is_live = False
        if reason == 'restart':
            await rungs.unpublish(ME)

    monkeypatch.setattr(TaskEngine, 'stop_task', stopping)
    try:
        await _call(rungs)
    except TaskError:
        pass
    assert log.markers == [_moved_by(mine)] and mine.unlogged_moves == []


# =============================================================================
# A RUN THAT RUN NOW OR A SCHEDULE STARTED RECORDS ITS VERSION
# =============================================================================


def _fired_listener(version):
    """The place's pipeline whose ``prompt_1`` listener says ``v<version>`` and is marked a source, as Run now needs."""
    pipeline = _pipeline(instructions=[f'v{version}'])
    prompt = next(c for c in pipeline['components'] if c['id'] == 'prompt_1')
    prompt['config'] = {**prompt.get('config', {}), 'mode': 'Source'}
    return pipeline


#: Where a firing's publication lives: the rung Run now is given, the row's slot, and the one user who calls by name
_AUDIENCES = {
    '@public': ('@public', 'org-1'),
    '@me': ('=user/user-a', 'user-a'),
}


def _publish_on(deployments, audience, version):
    """``acme.docBrain`` version ``version`` published on ``audience``: the row a call reads, the pointer Run now reads."""
    slot, _ = _AUDIENCES[audience]
    if audience == '@public':
        deployments.publish(version=version)
    deployments.deploy(
        slot, version=version, billing='' if audience == '@public' else 'team-1', pipeline=_fired_listener(version)
    )


def _one_user(audience):
    """The caller whose call by name reaches the fired run: on a one-user server the org's id, on ``@me`` its publisher."""
    caller = _caller(_AUDIENCES[audience][1])
    if audience == '@public':
        caller.organization['permissions'] = ['org.admin']  # the one user administers the one org
    return caller


@pytest.fixture(
    params=[('run now', '@public'), ('schedule', '@public'), ('run now', '@me'), ('schedule', '@me')],
    ids=lambda p: f'{p[0]} on {p[1]}',
)
def fires(request, monkeypatch, deployments):
    """One firing of ``prompt_1`` through the code of its door, ``deploy.run``'s or the scheduler's own, on a rung."""
    from unittest.mock import AsyncMock

    from ai.modules.task import task_scheduler
    from ai.modules.task.commands import cmd_pipe

    from .commands.test_cmd_deploy import _account_info, _make_conn

    door, audience = request.param
    slot, user = _AUDIENCES[audience]
    for name in ('deployments_mark_run', 'audit', 'deployments_record'):
        setattr(deployments, name, AsyncMock())
    for module in (cmd_pipe, task_scheduler):
        monkeypatch.setattr(module, 'account', deployments)

    async def fire(ts):
        ts.broadcast_server_event = AsyncMock()
        scheduler = task_scheduler.TaskScheduler(ts)
        deployments.deployments[('org-1', slot, 'acme.docBrain')]['schedules'] = {'prompt_1': {'cron': '* * * * *'}}
        before = set(ts._task_control)
        if door == 'run now':
            caller = _account_info(user_id=user)
            if audience == '@public':
                caller.organization['permissions'] = ['org.admin']
            conn = _make_conn(caller, scheduler=scheduler)
            conn._server = ts
            monkeypatch.setattr(type(conn), '_scheduler', scheduler, raising=False)
            await conn._deploy_run({}, {'projectId': 'acme.docBrain', 'sourceId': 'prompt_1', 'teamId': audience})
        else:
            record = {**deployments.deployments[('org-1', slot, 'acme.docBrain')], 'projectId': 'acme.docBrain'}
            scheduler.sync('org-1', record)
            await scheduler._start_run(scheduler._entries[(slot, 'acme.docBrain', 'prompt_1')])
        (started,) = set(ts._task_control) - before
        return ts._task_control[started]

    fire.audience = audience
    return fire


async def test_a_fired_run_is_of_the_version_it_fired(catalog, engines, deployments, fires):
    """Run now and a schedule record the version they start: its events, usage rows and status name it."""
    _publish_on(deployments, fires.audience, 3)
    control = await fires(_server())
    assert (control.version, control.pinned, control.trigger in ('manual', 'schedule')) == (3, False, True)


async def test_a_newer_version_called_by_name_beside_a_fired_run_never_joins_it(catalog, engines, deployments, fires):
    """
    R01-C04-06-b1. On a server with one user that user's id is the org's: their own ``@public`` run and the one Run now
    or a schedule started are one run, as a publisher's own ``@me`` run and its fired one are. Before, a call by name
    after version 2 was published joined the version 1 run, and the reply named no version. Now it is refused as the
    caller's own run of an older version is: a fired run's source drives itself, so it is never moved.
    """
    ts = _server()
    _publish_on(deployments, fires.audience, 1)
    fired = await fires(ts)
    _publish_on(deployments, fires.audience, 2)

    if fires.audience == '@me':
        # On @me the fired run is the publisher's with no caller, and the publisher's own call is keyed by them: two
        # runs. The call starts version 2 of its own and the fired run goes on, as before this change
        control = await _resolve(ts, 'acme.docBrain.prompt_1', _one_user('@me'), 'task.data')
        assert (control.version, _instructions(control)) == (2, ['v2'])
        assert control is not fired and (fired.version, fired.live) == (1, True)
        assert fired in ts._task_control.values() and _instructions(fired) == ['v1']
        return

    with pytest.raises(TaskError) as excinfo:
        await _resolve(ts, 'acme.docBrain.prompt_1', _one_user(fires.audience), 'task.data')

    assert (excinfo.value.code, excinfo.value.reason, excinfo.value.version) == (
        TaskError.ENGINE_UNAVAILABLE,
        'superseded',
        1,
    )
    assert str(excinfo.value).startswith("Version 1 of 'acme.docBrain.prompt_1' still runs on the ")
    assert str(excinfo.value).endswith('stop it and call it again to run the new version')
    assert list(ts._task_control.values()) == [fired] and (fired.version, fired.live) == (1, True)
    assert _instructions(fired) == ['v1']


async def test_a_deleted_versions_fired_run_ends_with_the_delete(catalog, engines, deployments, fires):
    """R02-C01-01-b1: a run Run now or a schedule started of a version, deleted once a newer one is published, ends."""
    ts = _server()
    _publish_on(deployments, fires.audience, 1)
    fired = await fires(ts)
    _publish_on(deployments, fires.audience, 2)

    assert await ts.release_version_holds('org-1', 'acme.docBrain', 1) == 1
    assert fired.key not in ts._task_control


async def test_a_firing_whose_version_is_deleted_while_it_loads_starts_no_run(
    catalog, engines, deployments, fires, monkeypatch
):
    """R02-C01-01-b1: the delete lands after the firing read its version, before its run registered: nothing runs."""
    ts = _server()
    _publish_on(deployments, fires.audience, 1)
    loaded = deployments.deployments_artifact

    async def artifact_then_delete(org_id, project_id, version):
        pipeline = await loaded(org_id, project_id, version)
        await ts.release_version_holds(org_id, project_id, version)  # the delete, while the firing loads
        return pipeline

    monkeypatch.setattr(deployments, 'deployments_artifact', artifact_then_delete)
    try:
        await fires(ts)
    except (TaskError, ValueError):  # Run now's caller is told; the scheduler logs its own refusal
        pass
    assert not [c for c in ts._task_control.values() if c.version == 1]
