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

"""One control per caller and pipe: what a request does with what already serves that pipe for its caller.

"What serves the pipe for me" is the caller's own live control of the address: the one under the caller's
sent-pipeline key first, then the caller's controls of the publications in ladder order (``@me``, each team in
the caller's order, ``@org``, ``@public``). A JSON request and a name request read it the same way.

- Nothing serves me: JSON starts a new sent control (isolated with ``--isolated``); a name starts the published
  version (isolated with ``--isolated``).
- JSON identical to what serves me: my control as it is. Different JSON: my control restarted in place, with the
  call's pipeline, ttl and trace level; a control of a publication is also moved to my sent-pipeline key (its
  publication link dropped, its owner me, its row a sent pipeline's).
- A name uses what serves me as it is; with ``--isolated`` my control is put on an isolated engine in place.
- An isolated control of mine wins every request of mine that is not isolated; only an isolated request with other
  settings or another pipeline replaces it, in place.
- ``useExisting`` attaches as it is. Nothing I send ever touches another caller's control.
- An in-place restart answers as ``restart_task`` does: the same token, ``reused``, ``converged: 'none'``.
"""

from __future__ import annotations

import copy
from typing import Any, Dict
from unittest.mock import MagicMock

import pytest

from ai.account.models import AccountInfo
from ai.constants import CONST_DEFAULT_MAX_THREADS, CONST_SPEND_ALLOW_MAX_SECONDS, CONST_SPEND_ALLOW_SECONDS
from ai.modules.task.engine_key import key_owner, properties_digest
from ai.modules.task.task_control import AppPipeRef, DeploymentRef, TaskControl, sent_key
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.task_server import ControlRegistry
from ai.modules.task.types import TaskError

from . import test_isolated_engine_key as isolated_tests
from . import test_task_engine_sharing as sharing
from .commands import test_cmd_submit as submit_tests
from .test_task_engine_sharing import ADDRESS, _pipeline, _server

# The runtime-model fixtures, shared with the engine-sharing tests
catalog = sharing.catalog
engines = sharing.engines
clock = sharing.clock
deployments = sharing.deployments
serving = sharing.serving
seeded = isolated_tests.seeded

#: The caller's teams, in their order: the home team first, then the team whose publication serves them
TEAMS = ('team-1', 'team-2')

#: The publication that serves the caller in these tests: team-2's
DEPLOYMENT = DeploymentRef(org_id='org-1', team_id='=team/team-2', project_id='acme.docBrain')

#: Another written instruction: the same shape, another configuration
BRIEF = ['Be brief.']


# =============================================================================
# HELPERS
# =============================================================================


def _account(user: str = 'user-a') -> AccountInfo:
    """A member of both teams, team-1 their home team, with every task permission on each."""
    perms = ['task.control', 'task.data', 'task.monitor']
    return AccountInfo(
        auth='rr_key',
        userId=user,
        devTeam='team-1',
        teamOrder=list(TEAMS),
        organization={
            'id': 'org-1',
            'name': '',
            'permissions': [],
            'teams': [{'id': team, 'name': team.capitalize(), 'permissions': perms} for team in TEAMS],
            'developerId': 'acme',
        },
    )


async def _send(ts, pipeline, *, user='user-a', developer_id='acme', app_id='', **arguments) -> Dict[str, Any]:
    """Send ``pipeline`` as ``user`` the way ``on_execute`` starts a sent pipeline; the start's reply."""
    request = {'command': 'execute', 'arguments': {'pipeline': copy.deepcopy(pipeline), **arguments}}
    return await ts.start_task(
        request,
        MagicMock(),
        wait_for_running=True,
        client_id=user,
        user_id=user,
        team_id='team-1',
        org_id='org-1',
        developer_id=developer_id,
        env_team='team-1',
        owner_account=_account(user),
        app_id=app_id,
    )


async def _call(ts, name: str = ADDRESS, *, user: str = 'user-a', **arguments) -> Dict[str, Any]:
    """Call ``name`` as ``user`` through ``submit`` with no data; the stamps."""
    return await submit_tests._submit(submit_tests._conn(ts, _account(user)), name=name, **arguments)


async def _attempt(call) -> Any:
    """The reply of ``call``, or the error it raised."""
    try:
        return await call
    except Exception as exc:
        return exc


def _of(ts, reply) -> TaskControl:
    """The registered control a reply names."""
    return ts._task_control[reply['token']]


async def _published(ts, deployments, *, user='user-a', **arguments) -> TaskControl:
    """Team-2's publication of the test pipeline, started for ``user`` by a name call."""
    deployments.deploy('=team/team-2')
    return _of(ts, await _call(ts, user=user, **arguments))


def _instructions(control) -> Any:
    """The prompt instructions ``control`` runs (None when its pipeline writes none)."""
    return control.pipeline['components'][1]['config'].get('instructions')


# =============================================================================
# NOTHING SERVES THE PIPE FOR ME
# =============================================================================


@pytest.mark.asyncio
async def test_with_nothing_serving_me_json_starts_a_new_sent_control(catalog, engines, deployments):
    """A new sent control on a shared engine; a source that drives itself gets an engine of its control's own."""
    ts = _server()
    reply = await _send(ts, _pipeline())
    control = _of(ts, reply)

    assert (reply['converged'], reply['reused']) == ('started', False)
    assert control.deployment is None and control.owner_id == 'user-a' and control.caller_id == 'user-a'
    assert control.task.shared and key_owner(control.task.engine_key) == ''

    scan = _of(ts, await _send(ts, _pipeline(project_id='docScan'), source='prompt_1'))
    assert not scan.task.shared and key_owner(scan.task.engine_key) == 'user-a'


@pytest.mark.asyncio
async def test_with_nothing_serving_me_isolated_json_starts_a_new_sent_control_on_an_isolated_engine(
    catalog, engines, deployments
):
    """``--isolated``: a new sent control on an engine of the caller's own, with the call's threads and args."""
    ts = _server()
    reply = await _send(ts, _pipeline(), threads=4, args=['--isolated'])
    control = _of(ts, reply)

    assert reply['converged'] == 'started' and control.isolated and control.deployment is None
    assert key_owner(control.task.engine_key) == 'user-a' and control.task._threads == 4


@pytest.mark.asyncio
async def test_with_nothing_serving_me_a_name_starts_the_published_version_on_a_shared_engine(
    catalog, engines, deployments
):
    """The publication starts for the caller on the shared engine of its shape."""
    ts = _server()
    deployments.deploy('=team/team-2')

    body = await _call(ts)
    control = _of(ts, body)

    assert (body['converged'], body['resolved'], body['version']) == ('started', '@team', 1)
    assert control.deployment == DEPLOYMENT and control.caller_id == 'user-a'
    assert control.task.shared and not control.isolated


@pytest.mark.asyncio
async def test_with_nothing_serving_me_an_isolated_name_starts_the_published_version_on_an_isolated_engine(
    catalog, engines, deployments
):
    """A name call with ``--isolated`` keeps its threads and args: the publication starts on an engine of mine."""
    ts = _server()
    deployments.deploy('=team/team-2')

    body = await _call(ts, threads=4, args=['--isolated'])
    control = _of(ts, body)

    assert body['converged'] == 'started' and body['ignored'] == []
    assert control.deployment == DEPLOYMENT and control.isolated
    assert key_owner(control.task.engine_key) == 'user-a'
    assert control.task._threads == 4 and control.task._launch_args['args'] == ['--isolated']


# =============================================================================
# MY SENT CONTROL
# =============================================================================


@pytest.mark.asyncio
async def test_identical_json_over_my_sent_control_uses_it_as_it_is(catalog, engines, deployments):
    """The same control answers; its ttl and trace level stay what they were."""
    ts = _server()
    first = await _send(ts, _pipeline(), ttl=600, pipelineTraceLevel='full')
    control = _of(ts, first)

    again = await _send(ts, _pipeline(), ttl=60, pipelineTraceLevel='summary')

    assert (again['token'], again['reused'], again['converged']) == (first['token'], True, 'none')
    assert (control.ttl, control.trace_level) == (600, 'full') and len(ts._task_control) == 1


@pytest.mark.asyncio
async def test_different_json_over_my_sent_control_restarts_it_in_place_with_the_calls_settings(
    catalog, engines, deployments
):
    """Another configuration: the same control, the call's pipeline, ttl and trace level; no second control."""
    ts = _server()
    first = await _send(ts, _pipeline(), ttl=600)
    control = _of(ts, first)

    again = await _send(ts, _pipeline(instructions=BRIEF), ttl=60, pipelineTraceLevel='full')

    assert (again['token'], again['reused'], again['converged']) == (first['token'], True, 'none')
    assert _instructions(control) == BRIEF and len(ts._task_control) == 1
    assert (control.ttl, control.trace_level) == (60, 'full')


@pytest.mark.asyncio
async def test_isolated_json_over_my_sent_control_restarts_it_in_place_onto_an_isolated_engine(
    catalog, engines, deployments
):
    """The same pipeline with ``--isolated``: the same control, moved to an engine of the caller's own."""
    ts = _server()
    first = await _send(ts, _pipeline())
    control = _of(ts, first)

    again = await _send(ts, _pipeline(), threads=4, args=['--isolated'])

    assert (again['token'], again['converged']) == (first['token'], 'none')
    assert control.isolated and len(ts._task_control) == 1
    assert again['engineKey'] == control.spec_engine_key and key_owner(control.spec_engine_key) == 'user-a'


# =============================================================================
# MY CONTROL OF A PUBLICATION
# =============================================================================


@pytest.mark.asyncio
async def test_identical_json_over_my_published_control_uses_it_as_it_is(catalog, engines, deployments):
    """The publication's run of the same pipeline answers the JSON; nothing new starts and nothing moves."""
    ts = _server()
    published = await _published(ts, deployments)

    reply = await _send(ts, _pipeline())

    assert (reply['token'], reply['reused'], reply['converged']) == (published.control_id, True, 'none')
    assert published.deployment == DEPLOYMENT and published.rung == 'team' and len(ts._task_control) == 1


@pytest.mark.asyncio
async def test_different_json_over_my_published_control_restarts_it_in_place_and_moves_it_to_my_sent_key(
    catalog, engines, deployments
):
    """The same token, now a sent pipeline's control: no publication, the caller its owner, the row a sent one's."""
    ts = _server()
    published = await _published(ts, deployments)
    old_index = published.index_key
    sent = _of(ts, await _send(ts, _pipeline(project_id='docOther')))

    reply = await _send(ts, _pipeline(instructions=BRIEF), ttl=60)

    assert (reply['token'], reply['reused'], reply['converged']) == (published.control_id, True, 'none')
    assert _instructions(published) == BRIEF and published.ttl == 60
    # Moved: its publication link gone, the caller its owner, the index key a sent pipeline's
    assert (published.deployment, published.version, published.pinned) == (None, None, False)
    assert (published.rung, published.owner_kind, published.owner_id) == (sent.rung, 'user', 'user-a')
    assert published.index_key == sent.index_key.replace('docOther', 'docBrain')
    # Re-stamped as a sent pipeline's row: the caller's org pays, the ledger team is the caller's home team
    assert published.billing == sent.billing and (published.teamId, published.env_team) == ('team-1', 'team-1')
    assert published.listing == sent.listing and published.trigger == sent.trigger
    # Every index follows: the old key and the deployment no longer find it, the new key and the caller do
    registry = ts._task_control
    assert registry.lookup(old_index) == [] and registry.for_deployment(DEPLOYMENT) == []
    assert registry.lookup(published.index_key) == [published]
    assert published in registry.for_owner('=user/user-a') and registry.for_owner('=team/team-2') == []
    assert published in registry.for_org('org-1') and len(registry) == 2


@pytest.mark.asyncio
async def test_isolated_json_over_my_published_control_moves_it_too(catalog, engines, deployments):
    """The publication's own pipeline sent with ``--isolated`` is a different request: restarted in place and moved."""
    ts = _server()
    published = await _published(ts, deployments)

    reply = await _send(ts, _pipeline(), args=['--isolated'])

    assert (reply['token'], reply['converged']) == (published.control_id, 'none')
    assert published.isolated and published.deployment is None and published.owner_kind == 'user'
    assert key_owner(published.spec_engine_key) == 'user-a'


@pytest.mark.asyncio
async def test_the_concurrency_limit_is_not_asked_for_a_move(catalog, engines, deployments, monkeypatch):
    """The moved control is already counted: an org at its limit still has its control moved."""
    ts = _server()
    published = await _published(ts, deployments)

    async def at_one(org_id):
        return 1

    monkeypatch.setattr(deployments, 'concurrency_limit', at_one)
    reply = await _attempt(_send(ts, _pipeline(instructions=BRIEF)))

    assert isinstance(reply, dict) and reply['token'] == published.control_id
    assert published.deployment is None and len(ts._task_control) == 1


@pytest.mark.asyncio
async def test_a_move_never_touches_my_published_control_once_its_stop_began(catalog, engines, deployments):
    """A stop ending the control passes it over: the JSON starts a control of its own, and nothing of it changes."""
    ts = _server()
    published = await _published(ts, deployments)
    registry = ts._task_control
    before = (
        published.control_id,
        published.key,
        published.index_key,
        published.deployment,
        published.version,
        published.billing,
        published.rung,
        published.owner,
        copy.deepcopy(published.pipeline),
        published.task,
    )
    published.stopping = 1

    reply = await _attempt(_send(ts, _pipeline(instructions=BRIEF)))

    assert isinstance(reply, dict) and reply['converged'] == 'started' and reply['token'] != published.control_id
    after = (
        published.control_id,
        published.key,
        published.index_key,
        published.deployment,
        published.version,
        published.billing,
        published.rung,
        published.owner,
        published.pipeline,
        published.task,
    )
    assert after == before
    assert registry.lookup(published.index_key) == [published] and registry.for_deployment(DEPLOYMENT) == [published]
    assert registry.for_owner('=team/team-2') == [published] and list(registry) == [published.key, reply['token']]


@pytest.mark.asyncio
async def test_a_move_its_credit_check_refuses_leaves_my_published_control_exactly_as_it_was(
    catalog, engines, deployments, monkeypatch, clock
):
    """The paying org of the moved run may not spend: nothing of the control, its row or the indexes changed."""
    ts = _server()
    published = await _published(ts, deployments)
    registry = ts._task_control

    def _state():
        return (
            published.control_id,
            published.key,
            published.index_key,
            published.deployment,
            published.version,
            published.pinned,
            published.billing,
            published.rung,
            published.owner,
            published.listing,
            copy.deepcopy(published.pipeline),
            published.spec_engine_key,
            published.task,
        )

    before = _state()

    async def broke(org_id):
        return 'Out of credits'

    # The org ran out after the publication started, and its verdict has come due
    clock.advance(CONST_SPEND_ALLOW_MAX_SECONDS)
    monkeypatch.setattr(deployments, 'check_spend', broke)
    refused = await _attempt(_send(ts, _pipeline(instructions=BRIEF)))

    assert type(refused).__name__ == 'OutOfCreditsError'
    assert _state() == before and list(registry) == [published.key]
    assert registry.lookup(published.index_key) == [published] and registry.for_deployment(DEPLOYMENT) == [published]
    assert registry.for_owner('=team/team-2') == [published] and registry.for_org('org-1') == [published]


@pytest.mark.asyncio
async def test_a_control_of_an_apps_own_pipe_is_still_refused_a_restart(catalog, engines, deployments):
    """A by-reference run runs the app's version as shipped: a different request for it is refused, nothing new starts."""
    ts = _server()
    reference = AppPipeRef(app_id='store.viewer', version=1, path='viewer.pipe', project_id='docBrain')

    async def by_reference(pipeline):
        request = {'command': 'execute', 'arguments': {'pipeline': copy.deepcopy(pipeline)}}
        return await ts.start_task(
            request,
            MagicMock(),
            client_id='user-a',
            user_id='user-a',
            team_id='team-1',
            org_id='org-1',
            developer_id='store',
            owner_account=_account(),
            app_id='store.viewer',
            by_reference=reference,
        )

    first = await by_reference(_pipeline())
    refused = await _attempt(by_reference(_pipeline(instructions=BRIEF)))

    assert isinstance(refused, TaskError) and refused.code == TaskError.INVALID_ARGUMENT and refused.field == 'token'
    assert list(ts._task_control) == [first['token']] and _instructions(_of(ts, first)) is None


# =============================================================================
# A NAME CALL
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['sent', 'published'])
async def test_a_name_uses_my_control_as_it_is(catalog, engines, deployments, kind):
    """By name, whatever serves the pipe for me answers as it is: no restart, nothing started."""
    ts = _server()
    if kind == 'sent':
        deployments.deploy('=team/team-2')
        mine = _of(ts, await _send(ts, _pipeline(instructions=BRIEF)))
    else:
        mine = await _published(ts, deployments)
    engine, pipeline = mine.task, copy.deepcopy(mine.pipeline)

    body = await _call(ts)

    assert (body['token'], body['converged']) == (mine.control_id, 'none')
    assert mine.task is engine and mine.pipeline == pipeline and len(ts._task_control) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['sent', 'published'])
async def test_an_isolated_name_moves_my_control_in_place_onto_an_isolated_engine(catalog, engines, deployments, kind):
    """The same pipeline, the same token, an engine of the caller's own with the call's threads and args."""
    ts = _server()
    if kind == 'sent':
        mine = _of(ts, await _send(ts, _pipeline(instructions=BRIEF)))
    else:
        mine = await _published(ts, deployments)
    pipeline, deployment = copy.deepcopy(mine.pipeline), mine.deployment

    body = await _call(ts, threads=4, args=['--isolated'])

    properties = properties_digest(4, ['--isolated'], 'org-1')
    assert (body['token'], body['converged'], body['ignored']) == (mine.control_id, 'none', [])
    assert mine.isolated and mine.pipeline == pipeline and mine.deployment == deployment
    assert body['engineKey'] == mine.spec_engine_key and f'+{properties}:user-a' in mine.spec_engine_key


@pytest.mark.asyncio
async def test_isolation_by_name_moves_only_me(catalog, engines, deployments):
    """Two callers on one shared engine: my isolated call moves my control; theirs stays where it runs."""
    ts = _server()
    mine = await _published(ts, deployments)
    theirs = _of(ts, await _call(ts, user='user-b'))
    shared = theirs.task
    assert mine.task is shared and shared.shared

    await _call(ts, args=['--isolated'])

    assert mine.isolated and key_owner(mine.spec_engine_key) == 'user-a'
    assert not theirs.isolated and theirs.task is shared and theirs.spec_engine_key == shared.engine_key
    assert theirs.key in shared.holds


# =============================================================================
# MY ISOLATED CONTROL WINS
# =============================================================================


@pytest.mark.asyncio
async def test_my_isolated_control_answers_json_that_is_not_isolated_and_lists_what_it_ignored(
    catalog, engines, deployments
):
    """Whatever the JSON says, the isolated run answers as it is; the reply names the pipeline and settings it ignored."""
    ts = _server()
    first = await _send(ts, _pipeline(), threads=4, args=['--isolated'])
    control = _of(ts, first)
    engine = control.task

    again = await _send(ts, _pipeline(instructions=BRIEF), threads=2)

    assert (again['token'], again['converged']) == (first['token'], 'none')
    assert set(again['ignored']) == {'pipeline', 'threads'}
    assert _instructions(control) is None and control.task is engine and control.isolated

    # The same pipeline, not isolated: the run answers, and only what was not applied is named
    same = await _send(ts, _pipeline())
    assert same['token'] == first['token'] and same['ignored'] == []


@pytest.mark.asyncio
async def test_my_isolated_control_answers_a_name_without_isolated(catalog, engines, deployments):
    """A name call that does not ask for isolation is answered by the isolated run as it is."""
    ts = _server()
    deployments.deploy('=team/team-2')
    first = await _send(ts, _pipeline(), args=['--isolated'])
    engine = _of(ts, first).task

    body = await _call(ts)

    assert (body['token'], body['converged']) == (first['token'], 'none') and _of(ts, body).task is engine


@pytest.mark.asyncio
async def test_an_isolated_name_with_the_same_threads_and_args_uses_my_isolated_control_as_it_is(
    catalog, engines, deployments
):
    """The same settings: nothing restarts, and the call's settings are not reported ignored."""
    ts = _server()
    first = await _send(ts, _pipeline(), threads=4, args=['--isolated'])
    control = _of(ts, first)
    engine, key = control.task, control.spec_engine_key

    body = await _call(ts, threads=4, args=['--isolated'])

    assert (body['token'], body['converged'], body['ignored']) == (first['token'], 'none', [])
    assert control.task is engine and control.spec_engine_key == key and not control.moved

    # No thread count named on either side: both run on the standard count, so they are the same settings
    plain = _of(ts, await _send(ts, _pipeline(project_id='docPlain'), args=['--isolated']))
    plain_engine = plain.task
    body = await _call(ts, 'acme.docPlain.webhook_1', args=['--isolated'])
    assert body['token'] == plain.control_id and plain.task is plain_engine and not plain.moved
    assert plain_engine._threads == CONST_DEFAULT_MAX_THREADS


@pytest.mark.asyncio
async def test_an_isolated_name_with_other_threads_or_args_restarts_my_isolated_control_in_place(
    catalog, engines, deployments
):
    """Other settings: the same pipeline restarted in place on the call's threads and args."""
    ts = _server()
    first = await _send(ts, _pipeline(instructions=BRIEF), threads=4, args=['--isolated'])
    control = _of(ts, first)

    body = await _call(ts, threads=8, args=['--isolated'])

    properties = properties_digest(8, ['--isolated'], 'org-1')
    assert (body['token'], body['converged']) == (first['token'], 'none')
    assert f'+{properties}:user-a' in control.spec_engine_key and _instructions(control) == BRIEF


@pytest.mark.asyncio
async def test_identical_isolated_json_uses_my_isolated_control_as_it_is(catalog, engines, deployments):
    """The same pipeline, threads and args with ``--isolated``: the isolated run answers as it is."""
    ts = _server()
    first = await _send(ts, _pipeline(), threads=4, args=['--isolated'])
    engine = _of(ts, first).task

    again = await _send(ts, _pipeline(), threads=4, args=['--isolated'])

    assert (again['token'], again['reused'], again['ignored']) == (first['token'], True, [])
    assert _of(ts, again).task is engine and len(ts._task_control) == 1


@pytest.mark.asyncio
async def test_different_isolated_json_restarts_my_isolated_control_in_place(catalog, engines, deployments):
    """Another pipeline with ``--isolated``: the isolated run restarted in place with it."""
    ts = _server()
    first = await _send(ts, _pipeline(), threads=4, args=['--isolated'])
    control = _of(ts, first)

    again = await _send(ts, _pipeline(instructions=BRIEF), threads=4, args=['--isolated'])

    assert (again['token'], again['converged']) == (first['token'], 'none')
    assert _instructions(control) == BRIEF and control.isolated and len(ts._task_control) == 1


@pytest.mark.asyncio
async def test_different_isolated_json_over_my_isolated_published_control_moves_it(catalog, engines, deployments):
    """An isolated run of a publication given another pipeline is restarted in place and moved to my sent key."""
    ts = _server()
    published = await _published(ts, deployments, args=['--isolated'])

    reply = await _send(ts, _pipeline(instructions=BRIEF), args=['--isolated'])

    assert (reply['token'], reply['converged']) == (published.control_id, 'none')
    assert published.deployment is None and published.owner_kind == 'user' and _instructions(published) == BRIEF


# =============================================================================
# USE EXISTING
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['sent', 'published'])
async def test_use_existing_attaches_as_it_is_and_lists_a_different_pipeline(catalog, engines, deployments, kind):
    """``useExisting``: my control answers as it runs; another pipeline is named in ``ignored`` and not applied."""
    ts = _server()
    if kind == 'sent':
        mine = _of(ts, await _send(ts, _pipeline()))
    else:
        mine = await _published(ts, deployments)

    reply = await _send(ts, _pipeline(instructions=BRIEF), useExisting=True)

    assert (reply['token'], reply['converged'], reply['ignored']) == (mine.control_id, 'none', ['pipeline'])
    assert _instructions(mine) is None and mine.deployment == (None if kind == 'sent' else DEPLOYMENT)


@pytest.mark.asyncio
async def test_use_existing_over_my_isolated_control_names_no_pipeline_when_it_sends_the_same_one(
    catalog, engines, deployments
):
    """The pipeline my isolated run runs, sent with ``useExisting`` and no isolation: attached, nothing ignored."""
    ts = _server()
    first = await _send(ts, _pipeline(), args=['--isolated'])

    reply = await _send(ts, _pipeline(), useExisting=True)

    assert (reply['token'], reply['converged'], reply['ignored']) == (first['token'], 'none', [])


# =============================================================================
# WHAT "IDENTICAL" COMPARES
# =============================================================================


@pytest.mark.asyncio
async def test_a_different_parameters_map_is_a_different_request(catalog, engines, deployments):
    """The parameters map is part of what runs: another map restarts the control in place with it."""
    ts = _server()
    first = await _send(ts, _pipeline(parameters={'tone': 'prompt_1.instructions'}))
    control = _of(ts, first)

    again = await _send(ts, _pipeline(parameters={'voice': 'prompt_1.instructions'}))

    assert again['token'] == first['token'] and control.parameters == {'voice': 'prompt_1.instructions'}


@pytest.mark.asyncio
async def test_another_seeded_node_version_is_a_different_request(catalog, engines, deployments, seeded):
    """The same JSON served another seeded node version: the control restarted in place onto it."""
    seeded.extend(['sha-1', 'sha-2'])
    ts = _server()
    first = await _send(ts, _pipeline())
    control = _of(ts, first)

    again = await _send(ts, _pipeline())

    assert again['token'] == first['token'] and len(ts._task_control) == 1
    assert control.platform_nodes['rocketride.prompt']['sha256'] == 'sha-2'


def _with_note() -> Dict[str, Any]:
    """The test pipeline with a sticky note on its canvas."""
    pipeline = _pipeline()
    pipeline['components'].append({'id': 'note_1', 'provider': 'annotation', 'config': {'text': 'Remember'}})
    return pipeline


def _laid_out() -> Dict[str, Any]:
    """The test pipeline with its components placed on the canvas."""
    pipeline = _pipeline()
    for index, component in enumerate(pipeline['components']):
        component['ui'] = {'position': {'x': 100 * index, 'y': 40}}
    return pipeline


def _renamed() -> Dict[str, Any]:
    """The test pipeline under another name and with a description."""
    return {**_pipeline(name='Another name'), 'description': 'What it does'}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('pipeline', 'arguments'),
    [
        (_with_note, {}),
        (_laid_out, {}),
        (_renamed, {}),
        (_pipeline, {'ttl': 5, 'pipelineTraceLevel': 'full', 'env': {'TONE': 'warm'}}),
    ],
    ids=['notes', 'layout', 'name-and-description', 'ttl-trace-level-and-env'],
)
async def test_what_identical_does_not_compare(catalog, engines, deployments, pipeline, arguments):
    """Notes, layout, name, description, ttl, trace level and env never make a request different."""
    ts = _server()
    first = await _send(ts, _pipeline(), ttl=600)
    control = _of(ts, first)
    pipeline_before, engine = copy.deepcopy(control.pipeline), control.task

    again = await _send(ts, pipeline(), **arguments)

    assert (again['token'], again['reused']) == (first['token'], True)
    assert control.pipeline == pipeline_before and control.task is engine and control.ttl == 600


# =============================================================================
# ONLY MY OWN CONTROL
# =============================================================================


@pytest.mark.asyncio
async def test_json_never_touches_another_callers_control(catalog, engines, deployments):
    """Other callers' sent and published controls of the same pipe stay exactly as they run."""
    ts = _server()
    theirs_published = await _published(ts, deployments, user='user-c')
    theirs_sent = _of(ts, await _send(ts, _pipeline(instructions=['Theirs.']), user='user-b'))
    theirs = (theirs_published, theirs_sent)
    before = [(c.control_id, c.index_key, copy.deepcopy(c.pipeline), c.deployment) for c in theirs]

    mine = await _send(ts, _pipeline(instructions=BRIEF))

    assert mine['token'] not in (theirs_published.control_id, theirs_sent.control_id)
    after = [(c.control_id, c.index_key, c.pipeline, c.deployment) for c in theirs]
    assert after == before


@pytest.mark.asyncio
async def test_a_pinned_call_at_the_published_version_leaves_my_sent_run(catalog, engines, deployments):
    """``:1`` at the published version starts a control of version 1 beside my sent run on @me, which is untouched."""
    ts = _server()
    deployments.deploy('=user/user-a')
    sent = _of(ts, await _send(ts, _pipeline(instructions=BRIEF)))

    body = await _call(ts, f'{ADDRESS}:1')

    assert body['token'] != sent.control_id and body['version'] == 1 and body['resolved'] == '@me'
    assert (_of(ts, body).version, _of(ts, body).pinned) == (1, True)
    assert _instructions(sent) == BRIEF and sent.deployment is None and sent.version is None


@pytest.mark.asyncio
async def test_a_pinned_call_never_answers_with_a_sent_run_under_its_publications_key(catalog, engines, deployments):
    """A ``:N`` call looks under its version's own key, never the @me key my sent run shares: the run is untouched.

    A caller's sent pipeline and their personal publication's run share the caller's @me key.
    """
    ts = _server()
    deployments.deploy('=user/user-a')
    sent = _of(ts, await _send(ts, _pipeline(instructions=BRIEF)))
    assert sent.index_key == f'me.user-a.user-a.{ADDRESS}'

    resolution = await ts.resolve_target(_account(), f'{ADDRESS}:1', 'task.data')

    assert resolution.control is not sent and resolution.started and resolution.control.index_key.endswith(':1')
    assert _instructions(sent) == BRIEF and sent.deployment is None and sent.version is None


@pytest.mark.asyncio
async def test_a_sent_control_is_indexed_under_the_callers_sent_key(catalog, engines, deployments):
    """The one helper that names the caller's sent-pipeline key names the key a sent start registers under."""
    ts = _server()
    plain = _of(ts, await _send(ts, _pipeline()))
    labelled = _of(ts, await _send(ts, _pipeline(), app_id='acme.viewer'))

    assert plain.index_key == sent_key('user-a', ADDRESS)
    assert labelled.index_key == sent_key('user-a', ADDRESS, app_id='acme.viewer') != plain.index_key


@pytest.mark.asyncio
async def test_app_labelled_json_looks_only_at_my_key_for_that_app(catalog, engines, deployments):
    """An app's request is answered by my control for that app alone, never by my plain run of the pipe."""
    ts = _server()
    plain = _of(ts, await _send(ts, _pipeline(), developer_id='store'))

    labelled = await _send(ts, _pipeline(instructions=BRIEF), developer_id='store', app_id='store.viewer')
    again = await _send(ts, _pipeline(), developer_id='store', app_id='store.viewer')

    assert labelled['token'] != plain.control_id and labelled['appId'] == 'store.viewer'
    assert again['token'] == labelled['token'] and _instructions(plain) is None
    assert _instructions(_of(ts, labelled)) is None


# =============================================================================
# THE REPLY
# =============================================================================


@pytest.mark.asyncio
async def test_an_in_place_restart_answers_as_a_restart_and_a_new_control_as_a_start(catalog, engines, deployments):
    """A new control: ``started``, not reused. In place: the same token, reused, ``none``, and no other field."""
    ts = _server()
    new = await _send(ts, _pipeline())

    restarted = await _send(ts, _pipeline(instructions=BRIEF))

    assert (new['converged'], new['reused']) == ('started', False)
    assert (restarted['token'], restarted['reused'], restarted['converged']) == (new['token'], True, 'none')
    assert set(restarted) == set(new)


# =============================================================================
# A START THAT PUTS MY CONTROL IN PLACE WAITS FOR ITS RUN
# =============================================================================


def _rewired() -> Dict[str, Any]:
    """The test pipeline with its prompt fed on another lane: another shape, so another engine."""
    pipeline = _pipeline()
    pipeline['components'][1]['input'] = [{'lane': 'text', 'from': 'webhook_1'}]
    return pipeline


def _listener(instructions) -> Dict[str, Any]:
    """A self-driven shape: the prompt as the entry source, as a listener's."""
    return {**_pipeline(project_id='docListen', instructions=instructions), 'source': 'prompt_1'}


def _runs_on_its_new_engine(control: TaskControl, old) -> bool:
    """Whether ``control`` holds a running engine of the key its spec runs on, not ``old``."""
    engine = control.task
    return (
        not control.moved
        and engine is not old
        and engine.is_live
        and engine.engine_key == control.spec_engine_key
        and control.key in engine.holds
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('again', 'arguments'),
    [(_rewired, {}), (_pipeline, {'args': ['--isolated']})],
    ids=['another-shape', 'isolated'],
)
async def test_an_edited_json_over_my_sent_control_answers_once_the_new_engine_runs(
    catalog, engines, deployments, again, arguments
):
    """The same token, reused, ``none``; and when it answers, the control holds the running engine of its new key."""
    ts = _server()
    first = await _send(ts, _pipeline())
    control = _of(ts, first)
    old = control.task

    reply = await _send(ts, again(), **arguments)

    assert (reply['token'], reply['reused'], reply['converged']) == (first['token'], True, 'none')
    assert set(reply) == set(first)
    assert _runs_on_its_new_engine(control, old) and reply['engineKey'] == control.task.engine_key


@pytest.mark.asyncio
async def test_an_edited_json_over_my_published_control_answers_once_the_moved_run_runs(catalog, engines, deployments):
    """A move to my sent key is a start too: the moved control runs on its new engine when the call answers."""
    ts = _server()
    published = await _published(ts, deployments)
    old = published.task

    reply = await _send(ts, _rewired())

    assert reply['token'] == published.control_id and published.deployment is None
    assert _runs_on_its_new_engine(published, old)


@pytest.mark.asyncio
async def test_an_edited_self_driven_pipeline_runs_without_another_request(catalog, engines, deployments):
    """A listener given another written value moves off the engine that wrote the old one and runs on its new one."""
    ts = _server()
    control = _of(ts, await _send(ts, _listener(['Answer dryly.'])))
    old = control.task
    old._build_task(old._pipeline)
    assert old.self_driven and old.started_config is not None

    await _send(ts, _listener(['Answer warmly.']))

    assert _runs_on_its_new_engine(control, old) and control.task.self_driven
    assert (old, 'restart') in engines and not old.is_live


@pytest.mark.asyncio
async def test_an_isolated_name_answers_once_my_isolated_run_runs(catalog, engines, deployments):
    """By name with ``--isolated``: my control in place on an isolated engine, running when the call answers."""
    ts = _server()
    mine = _of(ts, await _send(ts, _pipeline(instructions=BRIEF)))
    old = mine.task

    body = await _call(ts, threads=4, args=['--isolated'])

    assert (body['token'], body['converged']) == (mine.control_id, 'none')
    assert _runs_on_its_new_engine(mine, old) and mine.task._threads == 4


@pytest.mark.asyncio
async def test_a_request_open_on_the_old_engine_finishes_there(catalog, engines, deployments):
    """The engine the control left keeps the control's hold while a request it opened there is still open."""
    ts = _server()
    control = _of(ts, await _send(ts, _pipeline()))
    old = control.task
    old.admit_binding('still-open', control.key, None)

    await _send(ts, _rewired())

    assert _runs_on_its_new_engine(control, old)
    assert old.is_live and control.finishing_on(old) and control.key in old.holds and engines == []


@pytest.mark.asyncio
async def test_a_wake_the_credit_check_refuses_leaves_my_control_moved_for_its_next_request(
    catalog, engines, deployments, monkeypatch, clock
):
    """
    Credit refused when the new engine would be built: the restart stands, nothing is started.

    The control keeps its token and its new spec and waits, moved, for its next request, as a dormant control
    whose wake was refused does; a start once the org may spend again runs it.
    """
    ts = _server()
    first = await _send(ts, _pipeline())
    control = _of(ts, first)
    old = control.task
    asked = []

    async def refuse_the_wake(org_id):
        asked.append(org_id)
        return 'Out of credits' if len(asked) == 2 else None

    stop_task = TaskEngine.stop_task

    async def stop_while_the_org_comes_due(self, *args, **kwargs):
        await stop_task(self, *args, **kwargs)
        clock.advance(CONST_SPEND_ALLOW_MAX_SECONDS)

    # The org is due at the restart's own check, which allows it, and due again by the time the old
    # engine has stopped: the build of the new one finds it out of credit
    clock.advance(CONST_SPEND_ALLOW_MAX_SECONDS)
    monkeypatch.setattr(TaskEngine, 'stop_task', stop_while_the_org_comes_due)
    monkeypatch.setattr(deployments, 'check_spend', refuse_the_wake)
    refused = await _attempt(_send(ts, _rewired()))

    assert type(refused).__name__ == 'OutOfCreditsError' and asked == ['org-1', 'org-1']
    assert ts._task_control[first['token']] is control and len(ts._task_control) == 1
    assert control.moved and control.dormant and control.task is old and not old.is_live
    assert control.pipeline['components'][1]['input'][0]['lane'] == 'text'

    # A refused org is read again after the shortest wait: topped up, it runs
    clock.advance(CONST_SPEND_ALLOW_SECONDS)
    again = await _send(ts, _rewired())
    assert again['token'] == first['token'] and _runs_on_its_new_engine(control, old)


@pytest.mark.asyncio
async def test_a_wake_whose_engine_fails_to_start_leaves_my_control_moved_for_its_next_request(
    catalog, engines, deployments, monkeypatch
):
    """
    The new engine fails to start: the call fails with it, the restart stands, and no engine is left pooled.

    As for a dormant control whose engine failed to start again: the control keeps its token and its new spec
    and waits, moved, for its next request, which tries again.
    """
    ts = _server()
    first = await _send(ts, _pipeline())
    control = _of(ts, first)
    old = control.task
    start = TaskEngine.start_task

    async def failing_start(self):
        raise RuntimeError('no ports')

    monkeypatch.setattr(TaskEngine, 'start_task', failing_start)
    refused = await _attempt(_send(ts, _rewired()))

    assert isinstance(refused, RuntimeError) and str(refused) == 'no ports'
    assert ts._task_control[first['token']] is control and len(ts._task_control) == 1
    assert control.moved and control.dormant and control.task is old
    assert ts._engines.starting == frozenset() and all(engine is old for engine in ts._engines.values())

    monkeypatch.setattr(TaskEngine, 'start_task', start)
    again = await _send(ts, _rewired())
    assert again['token'] == first['token'] and _runs_on_its_new_engine(control, old)


@pytest.mark.asyncio
async def test_the_restart_verb_still_starts_nothing(catalog, engines, deployments):
    """``restart_task`` puts the spec in place and starts nothing: the control's next request brings its engine up."""
    ts = _server()
    control = _of(ts, await _send(ts, _pipeline()))
    old = control.task
    conn = MagicMock()
    conn._account_info = _account()

    reply = await ts.restart_task({'arguments': {'token': control.control_id, 'pipeline': _rewired()}}, conn=conn)

    assert (reply['token'], reply['converged']) == (control.control_id, 'none')
    assert control.moved and control.task is old and control.spec_engine_key != old.engine_key
    assert len(ts._engines) == 0 or all(engine is old for engine in ts._engines.values())


# =============================================================================
# THE REGISTRY'S MOVE
# =============================================================================


def _registered(**identity) -> TaskControl:
    """A control with ``identity``, its address and id set, as a start registers it."""
    control = TaskControl(
        control_id='=control/' + 'a' * 32,
        key='=control/' + 'a' * 32,
        developer_id='acme',
        address=ADDRESS,
        project_id='docBrain',
        source='webhook_1',
        **identity,
    )
    return control


def test_the_registry_moves_a_control_under_another_identity_with_every_index():
    """Same id; the name index, the owner, the deployment and the paying org are all the new identity's."""
    published = _registered(
        rung='team',
        owner_kind='team',
        userId='user-a',
        teamId='team-2',
        orgId='org-1',
        caller_id='user-a',
        deployment=DEPLOYMENT,
        version=1,
    )
    sent = TaskControl(
        rung='me', owner_kind='user', userId='user-a', caller_id='user-a', teamId='team-1', orgId='org-2'
    )
    registry = ControlRegistry({published.key: published})
    old_index = published.index_key

    registry.move(published, sent)

    assert registry[published.key] is published and len(registry) == 1
    assert (published.rung, published.owner, published.run_kind) == ('me', '=user/user-a', 'dev')
    assert (published.deployment, published.version) == (None, None)
    assert registry.lookup(old_index) == [] and registry.lookup(published.index_key) == [published]
    assert registry.for_owner('=team/team-2') == [] and registry.for_owner('=user/user-a') == [published]
    assert registry.for_deployment(DEPLOYMENT) == [] and registry.deployments() == []
    assert registry.for_org('org-1') == [] and registry.for_org('org-2') == [published]
    assert registry.sources_of('acme', 'docBrain') == ['webhook_1']


def test_the_registry_moves_only_the_control_registered_under_its_id():
    """A control that is not the registered one under its id is refused, and the registry is unchanged."""
    sent = {'rung': 'me', 'owner_kind': 'user', 'userId': 'user-a', 'caller_id': 'user-a', 'orgId': 'org-1'}
    registered = _registered(**sent)
    stranger = _registered(**sent)
    registry = ControlRegistry({registered.key: registered})

    with pytest.raises(KeyError):
        registry.move(
            stranger, TaskControl(rung='me', owner_kind='user', userId='user-b', caller_id='user-b', orgId='org-1')
        )

    assert registry[registered.key] is registered and stranger.userId == 'user-a'
