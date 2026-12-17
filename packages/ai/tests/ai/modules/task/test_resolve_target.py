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

import pytest

from ai.modules.task.address import (
    TEAM_OPTION_RETIRED,
    Address,
    Target,
    format_target,
    parse_target,
    refuse_team_option,
)
from ai.modules.task.task_control import RESOLVE_ATTACH, RESOLVE_READ, RESOLVE_START
from ai.modules.task.types import TaskError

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
    for control in old:
        control.version = 1
    reader = _team_reader(['task.data'])

    resolution = await ts.resolve_target(reader, 'acme.docBrain:2', 'task.data', mode=RESOLVE_READ)
    assert resolution.control is None and resolution.pin.version == 2

    # Without a version the rung's two live sources stand
    with pytest.raises(TaskError) as excinfo:
        await ts.resolve_target(reader, '=team/team-1/acme.docBrain', 'task.data', mode=RESOLVE_READ)
    assert excinfo.value.code == TaskError.SOURCE_REQUIRED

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
