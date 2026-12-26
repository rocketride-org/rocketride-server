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

"""A spec run started for an app (``appId`` on ``execute`` and ``rrext_submit``).

``appId`` is attribution only. The server checks its grammar and nothing
else: an id of an app that does not exist, that the caller never opened or
never subscribed to still runs, because naming an app grants nothing: the
caller (user, team, org) pays exactly as without it.

The run lives in the APP's namespace (so an organization with no developer
id can run a store app's spec), and its control, its index key, its trace
owner and its result stamps carry the app; the engine key never does, so the
same spec for two apps is two controls on one engine; a name call ignores the
argument; and a call that names no app behaves exactly as before.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest

import ai.account
from ai.modules.task import task_metrics
from ai.modules.task.address import validate_app_id
from ai.modules.task.task_control import DeploymentRef, TaskControl, control_key
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.task_server_facade import _InProcessConn
from ai.modules.task.types import TaskError

from . import test_task_engine_sharing as sharing
from .test_task_engine_sharing import ADDRESS, _caller, _pipeline, _server, _start, frame_written

# The runtime-model fixtures, shared with the engine-sharing tests
catalog = sharing.catalog
clock = sharing.clock
deployments = sharing.deployments
engines = sharing.engines
serving = sharing.serving

#: An app in another organization's namespace (the caller's is ``acme``). Nothing registers it anywhere
APP = 'store.viewer'

#: The address the test pipeline gets inside that app's namespace
APP_ADDRESS = 'store.docBrain.webhook_1'


# =============================================================================
# HELPERS
# =============================================================================


def _conn(ts, account) -> _InProcessConn:
    """An authenticated connection of ``account`` on ``ts``."""
    conn = _InProcessConn(ts)
    conn._account_info = account
    conn._authenticated = True
    return conn


async def _execute(conn, **arguments) -> Dict[str, Any]:
    """Run ``execute`` (what ``use()`` sends) and return the response body."""
    response = await conn.on_execute(conn.build_request('execute', arguments=arguments))
    return response['body']


async def _submit(conn, **arguments) -> Dict[str, Any]:
    """Run ``submit`` and return the response body."""
    response = await conn.on_rrext_submit(conn.build_request('rrext_submit', arguments=arguments))
    return response['body']


@pytest.fixture
def data_path(monkeypatch):
    """
    The engine's data path, in memory.

    An inline submit's process frame is answered as the engine answers it: the close body, the tree under the
    number the server's ``_caller`` named, in the wire form ``_send_data`` returns.
    """

    async def send(self, request: Dict[str, Any], *, on_send: Optional[Callable[[], None]] = None) -> Dict[str, Any]:
        frame_written(on_send)
        arguments = request['arguments']
        if arguments['subcommand'] == 'process':
            tree = self.trace_ref(arguments['_caller']['traceId'])
            return {'body': {'objects': 1, 'answer': 'ok', 'traceId': tree}}
        return {'body': {}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)


@pytest.fixture
def no_questions(monkeypatch):
    """The account questions an entitlement check would ask: none of them may be asked."""
    subscribed = AsyncMock(return_value=False)
    publisher = AsyncMock(return_value=None)
    listed = AsyncMock(return_value=[])
    monkeypatch.setattr(ai.account.account, 'has_subscription', subscribed, raising=False)
    monkeypatch.setattr(ai.account.account, 'get_org_of_developer_id', publisher, raising=False)
    monkeypatch.setattr(ai.account.account, 'publish_list', listed, raising=False)
    return (subscribed, publisher, listed)


# =============================================================================
# THE GRAMMAR: THE WHOLE CHECK
# =============================================================================


def test_an_app_id_is_a_registry_name_of_address_segments():
    """Two or more dot-free segments; a bare slug, a path or a stray character is refused naming the field."""
    assert validate_app_id('acme.viewer') == 'acme.viewer'
    assert validate_app_id('acme.tools.viewer') == 'acme.tools.viewer'
    for bad in ('viewer', '', None, 7, 'acme.', '.viewer', 'acme..viewer', 'acme/viewer.x', 'acme.vie wer', 'a.b@c'):
        with pytest.raises(TaskError) as err:
            validate_app_id(bad)
        assert err.value.code == TaskError.INVALID_ARGUMENT and err.value.field == 'appId'


@pytest.mark.asyncio
async def test_a_malformed_app_id_starts_nothing(catalog, engines, deployments, data_path):
    ts = _server()
    conn = _conn(ts, _caller())
    for bad in ('viewer', '', 'acme/viewer.x'):
        with pytest.raises(TaskError) as err:
            await _execute(conn, pipeline=_pipeline(), appId=bad)
        assert err.value.code == TaskError.INVALID_ARGUMENT and err.value.field == 'appId'
        with pytest.raises(TaskError) as err:
            await _submit(conn, pipeline=_pipeline(), appId=bad, data=b'x')
        assert err.value.code == TaskError.INVALID_ARGUMENT and err.value.field == 'appId'
    assert len(ts._task_control) == 0 and len(ts._engines) == 0


@pytest.mark.asyncio
async def test_an_unknown_and_unsubscribed_app_still_runs_and_no_entitlement_is_asked(
    catalog, engines, deployments, no_questions
):
    """Attribution, not a grant: an id nothing publishes runs, and the account is asked nothing about it.

    The account is asked about the pipeline's nodes, which resolve on the rail under the platform's
    namespace; no question names the app or its publisher.
    """
    ts = _server()
    body = await _execute(_conn(ts, _caller()), pipeline=_pipeline(), appId='nobody.nothing')
    assert (body['appId'], body['address']) == ('nobody.nothing', 'nobody.docBrain.webhook_1')
    assert ts._task_control[body['token']].app_id == 'nobody.nothing'
    for question in no_questions:
        for asked in question.await_args_list:
            assert 'nobody' not in repr(asked), asked


# =============================================================================
# THE INDEX KEY AND THE ENGINE KEY
# =============================================================================


def test_the_index_key_holds_the_app_of_a_sent_run_and_is_unchanged_without_one():
    """No app: the caller's key on @me. An app: its own key per app, on @me only, never with a version."""
    assert control_key('me', 'user-a', ADDRESS, 'user-a') == f'me.user-a.user-a.{ADDRESS}'
    assert control_key('me', 'user-a', ADDRESS, 'user-a', app_id='') == f'me.user-a.user-a.{ADDRESS}'
    assert control_key('me', 'user-a', APP_ADDRESS, 'user-a', app_id=APP) == f'me.user-a.user-a.{APP_ADDRESS}@{APP}'
    assert control_key('me', 'user-a', APP_ADDRESS, 'user-a', app_id=APP) != control_key(
        'me', 'user-a', APP_ADDRESS, 'user-a', app_id='store.other'
    )
    for rung in ('team', 'org', 'public'):
        with pytest.raises(ValueError):
            control_key(rung, 'owner', ADDRESS, 'user-a', app_id=APP)
    with pytest.raises(ValueError):
        control_key('me', 'user-a', ADDRESS, 'user-a', 1, app_id=APP)


def test_a_restart_keeps_the_controls_app():
    """The identity a restart checks its new spec on carries the app, so the address and both keys stay."""
    control = TaskControl(rung='me', userId='user-a', caller_id='user-a', address=APP_ADDRESS, app_id=APP)
    copied = control.identity_copy()
    assert (copied.app_id, copied.index_key) == (APP, control.index_key)


# =============================================================================
# THE RUN
# =============================================================================


@pytest.mark.asyncio
async def test_a_run_for_no_app_is_exactly_the_run_of_before(catalog, engines, deployments):
    """No appId: the caller's namespace, the plain index key, the policy engine key, no stamp."""
    ts = _server()
    body = await _execute(_conn(ts, _caller()), pipeline=_pipeline())
    control = ts._task_control[body['token']]
    assert (control.app_id, control.developer_id) == ('', 'acme')
    assert control.address == ADDRESS and control.index_key == f'me.user-a.user-a.{ADDRESS}'
    assert '+' not in control.task.engine_key and control.task.app_id == ''
    assert 'appId' not in body


@pytest.mark.asyncio
async def test_an_org_with_no_developer_id_is_still_refused_without_an_app(catalog, engines, deployments):
    """The namespace switch is the app's alone: a spec with no app needs the caller's own developer id."""
    with pytest.raises(TaskError) as err:
        await _execute(_conn(_server(), _caller(developer_id=None)), pipeline=_pipeline())
    assert err.value.code == TaskError.INVALID_ARGUMENT and err.value.field == 'developerId'


@pytest.mark.asyncio
async def test_an_org_with_no_developer_id_runs_a_spec_in_the_apps_namespace(catalog, engines, deployments):
    """The end user of a store app: the run is addressed in the app's namespace and stamped with the app."""
    ts = _server()
    body = await _execute(_conn(ts, _caller(developer_id=None)), pipeline=_pipeline(), appId=APP)

    control = ts._task_control[body['token']]
    assert (body['address'], body['appId']) == (APP_ADDRESS, APP)
    assert (control.developer_id, control.app_id) == ('store', APP)
    assert control.index_key == f'me.user-a.user-a.{APP_ADDRESS}@{APP}'
    # The engine is the shape's shared one: the app keys no engine, and a shared engine names none
    engine = control.task
    assert engine.shared and ':' not in engine.engine_key and '+' not in engine.engine_key
    assert engine.app_id == '' and engine._metrics_identity()['app_id'] == ''


@pytest.mark.asyncio
async def test_the_caller_pays_with_an_app_exactly_as_without(catalog, engines, deployments, data_path):
    """The app attributes; it never pays: the control, the request tree and the usage row name the caller's org, user and team."""
    ts = _server()
    caller = _caller(dev_team='team-0', teams=('team-0', 'team-1'))
    conn = _conn(ts, caller)

    # Isolated, so each run's engine is the caller's own and names who its owner's debit is written for
    plain = await _submit(conn, pipeline=_pipeline(), args=['--isolated'], data=b'hello')
    plain_owner = ts.trace_owners.owner(plain['traceId'])
    body = await _submit(conn, pipeline=_pipeline(), appId=APP, args=['--isolated'], data=b'hello')
    owner = ts.trace_owners.owner(body['traceId'])

    # Step 1: two controls, one payer: the caller's org, the caller, the caller's home team
    control = ts._task_control[body['token']]
    assert body['token'] != plain['token']
    for billing in (ts._task_control[plain['token']].billing, control.billing, plain_owner.billing, owner.billing):
        assert (billing.org_id, billing.user_id, billing.team_id) == ('org-1', 'user-a', 'team-0')
    assert (control.orgId, control.userId, control.teamId, control.caller_id) == ('org-1', 'user-a', 'team-0', 'user-a')
    # The engine the owner's debit is written for is the caller's too
    engine = control.task
    assert (engine.org_id, engine.client_id, engine.team_id) == ('org-1', 'user-a', 'team-0')

    # Step 2: the usage row written from that tree: the caller's columns, the app beside them
    sink = task_metrics.UsageSink(post=None)
    sink.post(
        task_metrics.TraceUsage(
            control_key=owner.control_key,
            billing=owner.billing,
            address=owner.address,
            rung=owner.rung,
            team=owner.team,
            version=owner.version,
            app_id=owner.app_id,
        ),
        {'tokens': 2.0},
    )
    [pending] = sink.pending.values()
    row = pending['row']
    assert (row['org_id'], row['user_id'], row['team_id'], row['app_id']) == ('org-1', 'user-a', 'team-0', APP)
    assert (row['context']['rung'], row['context']['pipe']) == ('me', 'store.docBrain')


@pytest.mark.asyncio
async def test_the_same_spec_for_two_apps_and_for_none_is_three_controls_on_one_engine(catalog, engines, deployments):
    """Usage never mixes: each app's run, and the run for no app, has its own control and index key on one engine."""
    ts = _server()
    conn = _conn(ts, _caller())

    plain = await _execute(conn, pipeline=_pipeline())
    first = await _execute(conn, pipeline=_pipeline(), appId='acme.viewer')
    second = await _execute(conn, pipeline=_pipeline(), appId='acme.editor')
    again = await _execute(conn, pipeline=_pipeline(), appId='acme.viewer')

    assert len({plain['token'], first['token'], second['token']}) == 3
    assert (again['token'], again['reused']) == (first['token'], True)
    # One namespace (the caller's own), so one address: the app alone sets them apart
    assert plain['address'] == first['address'] == second['address'] == ADDRESS
    # The app never changes which engine a run gets
    assert len({plain['engineKey'], first['engineKey'], second['engineKey']}) == 1
    keys = {ts._task_control[body['token']].index_key for body in (plain, first, second)}
    assert keys == {
        f'me.user-a.user-a.{ADDRESS}',
        f'me.user-a.user-a.{ADDRESS}@acme.viewer',
        f'me.user-a.user-a.{ADDRESS}@acme.editor',
    }


@pytest.mark.asyncio
async def test_use_existing_never_attaches_to_another_apps_control(catalog, engines, deployments):
    """A useExisting call attaches by project id inside one app: another app's live control of it is not this call's."""
    ts = _server()
    conn = _conn(ts, _caller())
    viewer = await _execute(conn, pipeline=_pipeline(instructions=['a']), appId='acme.viewer')
    editor = await _execute(conn, pipeline=_pipeline(instructions=['b']), appId='acme.editor', useExisting=True)
    same = await _execute(conn, pipeline=_pipeline(instructions=['c']), appId='acme.viewer', useExisting=True)
    assert editor['token'] != viewer['token'] and editor['reused'] is False
    assert (same['token'], same['reused'], same['ignored']) == (viewer['token'], True, ['pipeline'])


@pytest.mark.asyncio
async def test_a_submit_for_an_app_stamps_the_result_and_claims_its_tree_for_the_app(
    catalog, engines, deployments, data_path
):
    """The request tree's owner carries the app: what the usage row is written from."""
    ts = _server()
    body = await _submit(_conn(ts, _caller()), pipeline=_pipeline(), appId=APP, data=b'hello')

    assert (body['answer'], body['resolved'], body['appId'], body['address']) == ('ok', '@me', APP, APP_ADDRESS)
    owner = ts.trace_owners.owner(body['traceId'])
    assert (owner.app_id, owner.address, owner.rung) == (APP, APP_ADDRESS, 'me')


@pytest.mark.asyncio
async def test_the_engine_seeds_a_trees_usage_with_its_owners_app(catalog, engines):
    """Metering asks the engine who a tree belongs to: the accumulator it gets back names the app."""
    ts = _server()
    request = {'command': 'execute', 'arguments': {'pipeline': _pipeline()}}
    result = await ts.start_task(
        request,
        MagicMock(),
        client_id='user-a',
        user_id='user-a',
        team_id='team-1',
        org_id='org-1',
        developer_id='store',
        app_id=APP,
    )
    control = ts._task_control[result['token']]
    engine = control.task
    ts.trace_owners.claim(
        engine.trace_ref(7),
        control.key,
        11,
        billing=control.billing,
        address=control.address,
        rung=control.rung,
        app_id=control.app_id,
    )

    usage = engine._attribute_trace(7)
    assert (usage.app_id, usage.address, usage.rung) == (APP, APP_ADDRESS, 'me')
    assert (usage.billing.org_id, usage.billing.user_id, usage.billing.team_id) == ('org-1', 'user-a', 'team-1')
    # Released, the tree still names its app for a late bucket
    ts.trace_owners.release(engine.trace_ref(7))
    assert engine._attribute_trace(7).app_id == APP


@pytest.mark.asyncio
async def test_a_name_call_ignores_the_app_and_says_so(catalog, engines, deployments, data_path):
    """A publication is paid for through its publisher: appId on a name call is unchecked, unstamped and listed."""
    ts = _server()
    deployments.deploy('=team/team-1')
    body = await _submit(_conn(ts, _caller()), name=ADDRESS, appId='not an app id', data=b'hello')
    assert body['ignored'] == ['appId'] and 'appId' not in body
    control = ts._task_control[body['token']]
    assert control.app_id == '' and ts.trace_owners.owner(body['traceId']).app_id == ''


@pytest.mark.asyncio
async def test_a_name_call_never_attaches_to_a_control_an_app_started(catalog, engines, deployments, data_path):
    """An app's spec run sits under the app's own key: the bare name of its address does not find it."""
    ts = _server()
    conn = _conn(ts, _caller())
    started = await _execute(conn, pipeline=_pipeline(), appId='acme.viewer')
    assert started['address'] == ADDRESS
    with pytest.raises(TaskError) as err:
        await _submit(conn, name=ADDRESS, data=b'hello')
    assert err.value.code == TaskError.NOT_REGISTERED


@pytest.mark.asyncio
async def test_a_bare_name_passes_over_an_apps_spec_run_to_the_publication(catalog, engines, deployments):
    """Pins control_key's ``@<appId>`` suffix: a bare name never reaches a control an app started.

    The caller's own control on @me is the first a name tries; the app's run
    of that address is keyed apart, so with a publication to fall to the name
    answers from ``@me`` with a control of its own that names no app, and the
    app's control is left as it was.
    """
    ts = _server()
    deployments.deploy('=user/user-a', billing='team-1')
    started = await _execute(_conn(ts, _caller()), pipeline=_pipeline(), appId='acme.viewer')
    assert started['address'] == ADDRESS

    control = await sharing._resolve(ts, ADDRESS, _caller(), 'task.data')

    assert control.key != started['token']
    assert (control.rung, control.app_id, control.index_key) == ('me', '', f'me.user-a.user-a.{ADDRESS}')
    assert ts._task_control[started['token']].app_id == 'acme.viewer'


@pytest.mark.asyncio
async def test_a_published_rung_is_never_started_for_an_app(catalog, engines):
    """The trusted dispatch pays through the publication: an app there is refused, never dropped in silence."""
    ts = _server()
    request = {'command': 'execute', 'arguments': {'pipeline': _pipeline()}}
    with pytest.raises(ValueError):
        await ts.start_task(
            request,
            None,
            client_id='user-a',
            user_id='user-a',
            team_id='team-1',
            org_id='org-1',
            owner_kind='team',
            developer_id='acme',
            deployment=DeploymentRef(org_id='org-1', team_id='=team/team-1', project_id='acme.docBrain'),
            rung='team',
            app_id=APP,
        )


@pytest.mark.asyncio
async def test_start_task_takes_no_app_by_default(catalog, engines):
    """The helper every other test starts runs with passes no app: its control has none."""
    control = await _start(_server(), _pipeline())
    assert control.app_id == '' and control.index_key == f'me.user-a.user-a.{ADDRESS}'
