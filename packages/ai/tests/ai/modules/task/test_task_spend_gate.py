# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
EaaS answers a task's credit check, ``spend.check`` on the task channel.

The handler asks account.check_spend for the unit the server's record says
pays: a binding's control's org, or the task's own org for engine-level work
on a private engine; a failed ledger read is refused with a fixed message, and a refused pipe keeps its
OUT_OF_CREDITS code on the way back to the client. The same answer is the
engine-side backstop of the store gate (plan 8.4): a binding whose control
serves a paid listing is refused with SUBSCRIPTION_REQUIRED when the caller's
org holds no subscription, the verdict cached on the control.

The server asks the same question before anything runs: every start (a sent
pipeline, a name call, a schedule fire, a run-now), every repoint and every
engine a dormant control builds again asks the control's paying org, and a
refusal starts nothing and leaves a live control as it was.
"""

from __future__ import annotations

import asyncio
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import ai.account
from ai.account.base import OutOfCreditsError, SubscriptionRequiredError
from ai.constants import CONST_BILLING_UNAVAILABLE
from ai.modules.task import task_channel
from ai.modules.task.task_channel import ChannelRefused
from ai.modules.task.task_control import DeploymentRef, Listing, TaskControl, unattended_attribution
from ai.constants import CONST_SPEND_ALLOW_MAX_SECONDS, CONST_SPEND_ALLOW_SECONDS
from ai.modules.task.task_engine import CONST_NO_PAYING_UNIT, TaskEngine, _check_spend

#: An allow as the account of these tests gives it: it has no balance to run out of, so the longest window
ALLOWED = {'refusal': None, 'validFor': CONST_SPEND_ALLOW_MAX_SECONDS}
#: An allow on a paid listing: the shortest window, since the same answer carries the subscription
ALLOWED_ON_A_PAID_LISTING = {'refusal': None, 'validFor': CONST_SPEND_ALLOW_SECONDS}
from ai.modules.task.task_server_facade import start_server_task_as_team
from ai.modules.task.types import TaskError

from . import test_task_engine_sharing as sharing

# The runtime-model fixtures, shared with the engine-sharing tests
catalog = sharing.catalog
clock = sharing.clock
deployments = sharing.deployments
engines = sharing.engines
serving = sharing.serving

REFUSAL = 'Out of credits: add capacity on the Billing page to keep running pipelines'


def _task(org_id='org-1'):
    return TaskEngine(
        server=MagicMock(),
        id='t-1',
        project_id='p-1',
        source='s-1',
        engine_key='enginehash:u-1',
        address='acme.p-1.s-1',
        pipeline={},
        org_id=org_id,
    )


def test_the_credit_check_is_a_channel_command_for_the_whole_run():
    command = task_channel._commands['spend.check']

    assert command.handler is _check_spend and command.phase == task_channel.PHASE_RUN


@pytest.mark.asyncio
async def test_eaas_answers_with_what_the_account_says_for_the_tasks_own_org(monkeypatch):
    check = AsyncMock(return_value=REFUSAL)
    monkeypatch.setattr(ai.account.account, 'check_spend', check)

    reply = await _check_spend(_task('org-1'), {}, None)

    check.assert_awaited_once_with('org-1')
    assert reply.body == {'refusal': REFUSAL}


@pytest.mark.asyncio
async def test_engine_level_work_on_an_engine_with_no_org_is_refused_and_no_limit_is_asked(monkeypatch):
    """A payer with no org is nobody.

    The old expectation was wrong: it asked the limit of the empty org, which
    names no paying unit (a SaaS ledger answers that as out of credit, an OSS
    one as allowed).
    """
    check = AsyncMock(return_value=None)
    monkeypatch.setattr(ai.account.account, 'check_spend', check)

    reply = await _check_spend(_task(''), {}, None)

    assert reply.body == {'refusal': CONST_NO_PAYING_UNIT}
    check.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_ledger_read_is_refused_with_a_fixed_message(monkeypatch):
    monkeypatch.setattr(ai.account.account, 'check_spend', AsyncMock(side_effect=RuntimeError('database unavailable')))

    with pytest.raises(ChannelRefused) as refused:
        await _check_spend(_task(), {}, None)

    assert str(refused.value) == CONST_BILLING_UNAVAILABLE


@pytest.mark.asyncio
async def test_a_refused_pipe_keeps_its_code_on_the_way_back():
    task = _task()
    task._data_token = 'run-token'
    refused = {'type': 'response', 'success': False, 'message': REFUSAL, 'code': 'OUT_OF_CREDITS'}
    task._data_client = SimpleNamespace(dap_request=AsyncMock(return_value=refused), did_fail=lambda r: True)

    with pytest.raises(OutOfCreditsError, match='Out of credits') as exc_info:
        await task._send_data({'command': 'rrext_process', 'arguments': {'subcommand': 'open'}})
    assert exc_info.value.code == 'OUT_OF_CREDITS'


@pytest.mark.asyncio
async def test_a_bindings_paying_unit_is_asked_not_the_engine_starter(monkeypatch):
    """The binding's control pays (plan 8.3): its org is asked, whoever started the engine.

    The old expectation was wrong: it passed a caller with no binding id and
    asked that caller's org, so the limit checked was whatever org the caller
    named, not the unit the server's record debits.
    """
    check = AsyncMock(return_value=None)
    monkeypatch.setattr(ai.account.account, 'check_spend', check)
    task = _admitted_for('org-caller')
    assert task.org_id == 'org-1'  # the engine starter's org

    reply = await _check_spend(
        task, {'caller': {'orgId': 'org-caller', 'userId': 'u-a', 'correlationId': CORRELATION}}, None
    )

    check.assert_awaited_once_with('org-caller')
    assert reply.body == ALLOWED


# ---------------------------------------------------------------------------
# The store gate's engine-side backstop (plan 8.4)
# ---------------------------------------------------------------------------

CORRELATION = 'c' * 32


def _bound(mode='subscription', *, caller_org='org-2', rung='public'):
    """An engine with one binding EaaS admitted for a caller's control on a publication of ``mode``."""
    control = TaskControl(address='acme.docBrain.chat', orgId=caller_org, rung=rung, key='=control/' + 'a' * 32)
    control.deployment = DeploymentRef(org_id='org-1', team_id='@public', project_id='acme.docBrain')
    control.listing = Listing(mode=mode, plan='Pro')
    task = _task('org-1')
    task._server.control_by_key = lambda key: control if key == control.key else None
    task.admit_binding(CORRELATION, control.key, None)
    return task, control


def _caller(org='org-2'):
    """The arguments of a spend.check for the admitted binding."""
    return {'caller': {'orgId': org, 'userId': 'u-z', 'correlationId': CORRELATION}}


@pytest.fixture
def ledger(monkeypatch):
    """The account: credit always allowed; subscriptions per test."""
    subscribed = AsyncMock(return_value=False)
    check = AsyncMock(return_value=None)
    monkeypatch.setattr(ai.account.account, 'has_subscription', subscribed, raising=False)
    monkeypatch.setattr(ai.account.account, 'check_spend', check)
    return SimpleNamespace(has_subscription=subscribed, check_spend=check)


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['subscription', 'paywall'])
async def test_a_binding_on_a_paid_listing_without_a_subscription_is_refused_with_its_code(ledger, mode):
    """The refusal is named, so the engine's gate raises SubscriptionRequiredError; credit is not asked."""
    task, control = _bound(mode)

    reply = await _check_spend(task, _caller(), None)

    assert reply.body['code'] == SubscriptionRequiredError.code
    assert 'acme.docBrain' in reply.body['refusal'] and "'Pro'" in reply.body['refusal']
    ledger.has_subscription.assert_awaited_once_with('org-2', 'acme.docBrain')
    ledger.check_spend.assert_not_awaited()
    assert control.subscription_allowed_at == 0.0


@pytest.mark.asyncio
@pytest.mark.parametrize('asked', [42.0, 1.0, 10_000.0], ids=['between', 'below-the-shortest', 'above-the-longest'])
async def test_an_allow_stands_for_the_longest_whatever_time_the_account_names(monkeypatch, asked):
    """The server watches the org itself and tells the task when it runs out, so the task's allow is the longest.

    The time the account names is when the server looks at the org again (the credit watch), not how long the
    task trusts its allow.
    """
    monkeypatch.setattr(ai.account.account, 'check_spend', AsyncMock(return_value=None))
    allow_seconds = AsyncMock(return_value=asked)
    monkeypatch.setattr(ai.account.account, 'spend_allow_seconds', allow_seconds)

    reply = await _check_spend(_task('org-1'), {}, None)

    assert reply.body == ALLOWED
    allow_seconds.assert_awaited_once_with('org-1')


@pytest.mark.asyncio
async def test_tasks_of_one_org_ask_the_account_once(monkeypatch):
    """One record per paying org: the second task's question is answered from it."""
    check = AsyncMock(return_value=None)
    monkeypatch.setattr(ai.account.account, 'check_spend', check)

    for _ in range(3):
        reply = await _check_spend(_task('org-1'), {}, None)
        assert reply.body == ALLOWED

    check.assert_awaited_once_with('org-1')


@pytest.mark.asyncio
async def test_a_refusal_names_no_time_and_the_account_is_not_asked_for_one(monkeypatch):
    monkeypatch.setattr(ai.account.account, 'check_spend', AsyncMock(return_value=REFUSAL))
    allow_seconds = AsyncMock(return_value=60.0)
    monkeypatch.setattr(ai.account.account, 'spend_allow_seconds', allow_seconds)

    reply = await _check_spend(_task('org-1'), {}, None)

    assert reply.body == {'refusal': REFUSAL}
    allow_seconds.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_subscriber_passes_on_to_the_credit_check_and_the_verdict_is_cached(ledger):
    """An allow stands on the control for the window: the next binding asks no subscription question."""
    task, control = _bound()
    ledger.has_subscription.return_value = True

    for _ in range(3):
        reply = await _check_spend(task, _caller(), None)
        assert reply.body == ALLOWED_ON_A_PAID_LISTING

    assert ledger.has_subscription.await_count == 1
    # The org's credit is the watch's: read once, however many bindings ask
    assert ledger.check_spend.await_count == 1
    assert control.subscription_allowed_at > 0.0


@pytest.mark.asyncio
async def test_the_verdict_is_asked_again_after_the_window_and_a_refusal_never_stands(ledger):
    """A lapsed subscription is found once the window passes; a refusal is asked again every time."""
    task, control = _bound()
    ledger.has_subscription.return_value = True
    await _check_spend(task, _caller(), None)

    # The window lapsed and so did the subscription
    control.subscription_allowed_at -= 3600
    ledger.has_subscription.return_value = False
    for _ in range(2):
        reply = await _check_spend(task, _caller(), None)
        assert reply.body['code'] == SubscriptionRequiredError.code
    assert ledger.has_subscription.await_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'mode, caller_org, rung',
    [('free', 'org-2', 'public'), ('subscription', 'org-1', 'public'), ('subscription', 'org-2', 'me')],
    ids=['free', 'publisher-org', 'own-rung'],
)
async def test_a_binding_that_needs_no_subscription_is_never_asked(ledger, mode, caller_org, rung):
    """A free listing, the publisher's own org and the caller's own rungs go straight to the credit check."""
    task, _control = _bound(mode, caller_org=caller_org, rung=rung)

    reply = await _check_spend(task, _caller(caller_org), None)

    assert reply.body == ALLOWED
    ledger.has_subscription.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_binding_the_server_never_admitted_is_not_a_controls(ledger):
    """The control is found by the server's record of the binding, never by what the subprocess claims.

    The old expectation was wrong: it answered no refusal and went on to ask
    the credit of the org the caller named, though no record of the binding
    could say who pays. With nobody to name, the pipe is refused.
    """
    task, _control = _bound()

    reply = await _check_spend(task, {'caller': {'orgId': 'org-2', 'correlationId': 'f' * 32}}, None)

    assert reply.body == {'refusal': CONST_NO_PAYING_UNIT}
    ledger.has_subscription.assert_not_awaited()
    ledger.check_spend.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_subscription_read_is_refused_with_the_fixed_message(ledger):
    """No answer, no pipe: a store that cannot say is never read as subscribed."""
    task, _control = _bound()
    ledger.has_subscription.side_effect = RuntimeError('database unavailable')

    with pytest.raises(ChannelRefused) as refused:
        await _check_spend(task, _caller(), None)

    assert str(refused.value) == CONST_BILLING_UNAVAILABLE


@pytest.mark.asyncio
async def test_a_subscription_refusal_keeps_its_code_on_the_way_back():
    """The engine's refusal crosses the data hop as SubscriptionRequiredError."""
    task = _task()
    task._data_token = 'run-token'
    refused = {'type': 'response', 'success': False, 'message': 'needs a subscription', 'code': 'SUBSCRIPTION_REQUIRED'}
    task._data_client = SimpleNamespace(dap_request=AsyncMock(return_value=refused), did_fail=lambda r: True)

    with pytest.raises(SubscriptionRequiredError, match='needs a subscription') as exc_info:
        await task._send_data({'command': 'rrext_process', 'arguments': {'subcommand': 'open'}})
    assert exc_info.value.code == 'SUBSCRIPTION_REQUIRED'


# =============================================================================
# R525: WHOSE LIMIT IS CHECKED COMES FROM THE SERVER'S RECORD OF THE BINDING
# =============================================================================


def _admitted_for(control_org='org-a', caller_org=None, shared=False):
    """
    An engine of org-1 with one binding EaaS admitted under a control of ``control_org``.

    The record holds the binding's control and the caller it was opened for,
    whose own organization is ``caller_org`` (the control's org by default).
    """
    from ai.account.models import AccountInfo

    control = TaskControl(address='acme.docBrain.chat', orgId=control_org, rung='public', key='=control/' + 'b' * 32)
    task = _task('org-1')
    task.shared = shared
    task._server.control_by_key = lambda key: control if key == control.key else None
    org = caller_org or control_org
    caller = AccountInfo(userId='u-a', organization={'id': org, 'name': '', 'permissions': [], 'teams': []})
    task.admit_binding(CORRELATION, control.key, caller)
    return task


def _asked(ledger):
    """The orgs whose credit was asked, in order."""
    return [call.args[0] for call in ledger.check_spend.await_args_list]


@pytest.mark.asyncio
@pytest.mark.parametrize('shared', [False, True], ids=['private', 'shared'])
async def test_a_caller_naming_another_org_than_the_server_stamped_is_refused_and_no_limit_is_asked(ledger, shared):
    task = _admitted_for('org-a', shared=shared)

    reply = await _check_spend(
        task, {'caller': {'orgId': 'org-b', 'userId': 'u-a', 'correlationId': CORRELATION}}, None
    )

    assert reply.body == {'refusal': CONST_NO_PAYING_UNIT}
    assert _asked(ledger) == []


@pytest.mark.asyncio
async def test_a_binding_that_ended_is_refused(ledger):
    task = _admitted_for('org-a')
    task.end_binding(CORRELATION)

    reply = await _check_spend(task, {'caller': {'orgId': 'org-a', 'correlationId': CORRELATION}}, None)

    assert reply.body == {'refusal': CONST_NO_PAYING_UNIT}
    assert _asked(ledger) == []


@pytest.mark.asyncio
async def test_a_binding_whose_control_is_gone_is_refused(ledger):
    task = _admitted_for('org-a')
    task._server.control_by_key = MagicMock(side_effect=TaskError(TaskError.NOT_REGISTERED, 'no such control'))

    reply = await _check_spend(task, {'caller': {'orgId': 'org-a', 'correlationId': CORRELATION}}, None)

    assert reply.body == {'refusal': CONST_NO_PAYING_UNIT}
    assert _asked(ledger) == []


@pytest.mark.asyncio
async def test_a_caller_that_names_no_org_is_checked_on_the_bindings_paying_unit(ledger):
    task = _admitted_for('org-a')

    reply = await _check_spend(task, {'caller': {'userId': 'u-a', 'correlationId': CORRELATION}}, None)

    assert reply.body == ALLOWED
    assert _asked(ledger) == ['org-a']


@pytest.mark.asyncio
@pytest.mark.parametrize('caller_org', [None, 'org-a'], ids=['caller-no-org', 'caller-org'])
async def test_a_recorded_binding_whose_control_carries_no_org_is_refused_and_no_limit_is_asked(ledger, caller_org):
    """The control pays; a control with no org names nobody, whatever org its caller is in."""
    task = _admitted_for(control_org='', caller_org=caller_org)
    named = {'orgId': caller_org} if caller_org else {}

    reply = await _check_spend(task, {'caller': {**named, 'userId': 'u-a', 'correlationId': CORRELATION}}, None)

    assert reply.body == {'refusal': CONST_NO_PAYING_UNIT}
    assert _asked(ledger) == []


@pytest.mark.asyncio
async def test_work_with_no_binding_id_on_a_private_engine_is_checked_on_the_owners_org_whatever_org_it_names(ledger):
    task = _admitted_for('org-a')

    reply = await _check_spend(task, {'caller': {'orgId': 'org-b', 'userId': 'u-z'}}, None)

    assert reply.body == ALLOWED
    assert _asked(ledger) == ['org-1']


@pytest.mark.asyncio
async def test_work_with_no_binding_id_on_a_shared_engine_is_refused_whatever_org_it_names(ledger):
    task = _admitted_for('org-a', shared=True)

    reply = await _check_spend(task, {'caller': {'orgId': 'org-b', 'userId': 'u-z'}}, None)

    assert reply.body == {'refusal': CONST_NO_PAYING_UNIT}
    assert _asked(ledger) == []


@pytest.mark.asyncio
async def test_an_admins_dev_run_on_another_orgs_team_is_checked_on_the_teams_org_that_pays(ledger):
    """Who is checked now: the run's usage is debited to the team's org, so that org's limit applies.

    Before, the limit checked was the admin's own org, while the usage went to the team's org.
    """
    task = _admitted_for(control_org='org-team', caller_org='org-admin')

    reply = await _check_spend(
        task, {'caller': {'orgId': 'org-admin', 'userId': 'u-a', 'correlationId': CORRELATION}}, None
    )

    assert reply.body == ALLOWED
    assert _asked(ledger) == ['org-team']


@pytest.mark.asyncio
async def test_a_caller_who_switched_active_org_is_checked_on_the_org_their_control_pays_from(ledger):
    """Who is checked now: a control opened before the switch still pays from the org it was opened in.

    Before, the limit checked was the caller's new active org, while the usage went to the control's org.
    """
    task = _admitted_for(control_org='org-old', caller_org='org-new', shared=True)

    reply = await _check_spend(
        task, {'caller': {'orgId': 'org-new', 'userId': 'u-a', 'correlationId': CORRELATION}}, None
    )

    assert reply.body == ALLOWED
    assert _asked(ledger) == ['org-old']


def test_the_no_paying_unit_refusal_names_no_engine_kind():
    """R525 (CodeRabbit AZcgW): the one refusal also answers a private engine's binding, so it says nobody can pay, not why on a shared engine."""
    assert CONST_NO_PAYING_UNIT.startswith('No paying unit can be named for this pipe')
    assert 'shared engine' not in CONST_NO_PAYING_UNIT


# =============================================================================
# THE START CREDIT CHECK: EVERY START, REPOINT AND ENGINE BUILD
# =============================================================================


def _nothing_started(ts) -> bool:
    """Whether ``ts`` holds no control and no engine."""
    return len(ts._task_control) == 0 and len(ts._engines) == 0


def _refusing(account) -> AsyncMock:
    """Make ``account`` refuse every org's spend; the check, to read who was asked."""
    check = AsyncMock(return_value=REFUSAL)
    account.check_spend = check
    return check


@pytest.mark.asyncio
async def test_a_name_call_start_is_refused_on_the_callers_paying_org_and_starts_nothing(catalog, engines, deployments):
    """A caller of another org starts org-1's @public pipe by name: their own org pays, so their org is asked."""
    deployments.publish(org='org-1')
    stranger = sharing._caller('user-z', dev_team='team-z', teams=('team-z',), org='org-2', developer_id='globex')
    ts = sharing._server()
    check = _refusing(deployments)

    with pytest.raises(OutOfCreditsError) as err:
        await sharing._resolve(ts, sharing.ADDRESS, stranger, 'task.data')

    assert err.value.code == 'OUT_OF_CREDITS'
    check.assert_awaited_once_with('org-2')
    assert _nothing_started(ts)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'trigger, audience',
    [('schedule', '=team/team-1'), ('manual', '@public')],
    ids=['schedule-fire', 'run-now'],
)
async def test_a_fire_with_no_caller_is_refused_on_its_paying_org_and_starts_nothing(
    catalog, engines, deployments, trigger, audience
):
    """A schedule fire and a run-now come through the trusted dispatch: the run's org pays and is asked."""
    deployments.deploy(audience, billing='team-1')
    pipeline = await deployments.deployments_artifact('org-1', 'acme.docBrain', 1)
    pipeline['source'] = 'webhook_1'
    ts = sharing._server()
    check = _refusing(deployments)

    with pytest.raises(OutOfCreditsError) as err:
        await start_server_task_as_team(
            ts,
            pipeline,
            attribution=unattended_attribution(audience, org_id='org-1', billing_stamp='team-1'),
            deployment=DeploymentRef(org_id='org-1', team_id=audience, project_id='acme.docBrain'),
            trigger=trigger,
        )

    assert err.value.code == 'OUT_OF_CREDITS'
    check.assert_awaited_once_with('org-1')
    assert _nothing_started(ts)


@pytest.mark.asyncio
async def test_a_repoint_is_refused_and_the_control_stays_on_its_version(catalog, engines, deployments, clock):
    """A promotion moves the caller's run to version 2 on its next call: refused, version 1 keeps running."""
    deployments.deploy('=team/team-1', version=1, pipeline=sharing._pipeline(instructions=['v1']))
    ts = sharing._server()
    caller = sharing._caller('user-a')
    first = await sharing._resolve(ts, sharing.ADDRESS, caller, 'task.data')
    engine, spec = first.task, copy.deepcopy(first.pipeline)
    check = _refusing(deployments)
    # The org ran out since the first call, and the sweep has looked at it again
    clock.advance(CONST_SPEND_ALLOW_MAX_SECONDS)
    await asyncio.gather(*ts.sweep_credit())
    deployments.deploy('=team/team-1', version=2, pipeline=sharing._pipeline(instructions=['v2']))

    with pytest.raises(OutOfCreditsError):
        await sharing._resolve(ts, sharing.ADDRESS, caller, 'task.data')

    check.assert_awaited_once_with('org-1')
    assert (first.version, first.pipeline, first.task) == (1, spec, engine)
    assert list(ts._task_control) == [first.key] and list(ts._engines.values()) == [engine]


@pytest.mark.asyncio
async def test_a_dormant_controls_engine_build_is_refused_and_the_control_stays_dormant(
    catalog, engines, clock, monkeypatch
):
    """The engine a dormant control would start again is not built for an org that may not spend."""
    ts = sharing._server()
    control = await sharing._start(ts, sharing._pipeline(), user='user-a', org='org-2', ttl=3600)
    stopped = control.task
    await sharing._idle_out(ts, clock)
    assert control.dormant
    check = AsyncMock(return_value=REFUSAL)
    monkeypatch.setattr(ai.account.account, 'check_spend', check, raising=False)

    with pytest.raises(OutOfCreditsError) as err:
        await ts.ensure_engine(control)

    assert err.value.code == 'OUT_OF_CREDITS'
    check.assert_awaited_once_with('org-2')
    assert control.dormant and control.task is stopped and len(ts._engines) == 0
    assert ts._task_control[control.key] is control


@pytest.mark.asyncio
async def test_only_the_wake_that_builds_the_engine_asks_and_a_live_engine_asks_nothing(
    catalog, engines, clock, monkeypatch
):
    """Two dormant holders of one engine: the first builds it and its org is asked; the second joins, unasked.

    A request through a control whose engine runs asks nothing either: the
    data path checks each request on its own.
    """
    ts = sharing._server()
    a = await sharing._start(ts, sharing._pipeline(), user='user-a', org='org-a', ttl=3600)
    b = await sharing._start(ts, sharing._copy(), user='user-b', org='org-b', ttl=3600)
    assert a.task is b.task
    await sharing._idle_out(ts, clock)
    assert a.dormant and b.dormant
    check = AsyncMock(return_value=None)
    monkeypatch.setattr(ai.account.account, 'check_spend', check, raising=False)

    engine = await ts.ensure_engine(a)
    assert await ts.ensure_engine(b) is engine
    assert await ts.ensure_engine(a) is engine

    check.assert_awaited_once_with('org-a')
    assert engine.holds == {a.key, b.key}
