# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The credit watch: the server's one record of each paying org's credit, and the sweep that keeps it.

The account is asked about an org once, however many tasks, controls and
requests of that org ask the server, and again only when the org is due: soon
for an org nearly out of credit or refused, seldom for one with plenty. An org
that runs out is stopped: the engines running its work are told to forget the
allows their tasks hold, so the pipes the server never sees are refused too.

Times are driven by hand (``clock``); nothing here waits.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import ai.account
from ai.constants import CONST_SPEND_ALLOW_MAX_SECONDS, CONST_SPEND_ALLOW_SECONDS, CONST_SPEND_STOP_COMMAND
from ai.account.base import AccountBase
from ai.modules.task import task_engine as task_engine_module
from ai.modules.task.credit_watch import CreditWatch
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.types import EngineState

from . import test_task_engine_sharing as sharing

# The runtime-model fixtures, shared with the engine-sharing tests
catalog = sharing.catalog
clock = sharing.clock
engines = sharing.engines

REFUSAL = 'Out of credits: add capacity on the Billing page to keep running pipelines'


@pytest.fixture
def ledger(monkeypatch):
    """The account's two answers about an org's credit, set by the test: allowed, for the longest wait."""
    answers = MagicMock()
    answers.check_spend = AsyncMock(return_value=None)
    answers.spend_allow_seconds = AsyncMock(return_value=CONST_SPEND_ALLOW_MAX_SECONDS)
    monkeypatch.setattr(ai.account.account, 'check_spend', answers.check_spend, raising=False)
    monkeypatch.setattr(ai.account.account, 'spend_allow_seconds', answers.spend_allow_seconds, raising=False)
    return answers


async def _swept(reads) -> None:
    """Wait for the reads a sweep started (the sweep itself waits for none); a failed read is the sweep's to log."""
    await asyncio.gather(*reads, return_exceptions=True)


def _watch(stops=None) -> CreditWatch:
    """A watch that records the orgs it stops in ``stops``."""
    watch = CreditWatch()
    watch.reset(on_stop=stops.append if stops is not None else None)
    return watch


# =============================================================================
# ONE RECORD PER ORG
# =============================================================================


@pytest.mark.asyncio
async def test_an_org_is_asked_about_once_until_it_is_due(ledger, clock):
    watch = _watch()

    for _ in range(5):
        assert await watch.verdict('org-1') is None
    assert ledger.check_spend.await_count == 1

    clock.advance(CONST_SPEND_ALLOW_MAX_SECONDS - 1)
    assert await watch.verdict('org-1') is None
    assert ledger.check_spend.await_count == 1

    clock.advance(1)
    assert await watch.verdict('org-1') is None
    assert ledger.check_spend.await_count == 2


@pytest.mark.asyncio
async def test_each_org_has_its_own_verdict(ledger, clock):
    watch = _watch()
    ledger.check_spend.side_effect = lambda org_id: REFUSAL if org_id == 'org-broke' else None

    assert await watch.verdict('org-rich') is None
    assert await watch.verdict('org-broke') == REFUSAL

    assert (watch.refusal('org-rich'), watch.refusal('org-broke'), watch.refusal('org-unknown')) == (
        None,
        REFUSAL,
        None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('named', 'waits'),
    [
        (42.0, 42.0),
        (1.0, CONST_SPEND_ALLOW_SECONDS),
        (0.0, CONST_SPEND_ALLOW_SECONDS),
        (float('nan'), CONST_SPEND_ALLOW_SECONDS),
        (10_000.0, CONST_SPEND_ALLOW_MAX_SECONDS),
        (float('inf'), CONST_SPEND_ALLOW_MAX_SECONDS),
    ],
    ids=['as-named', 'not-shorter', 'zero', 'not-a-number', 'not-longer', 'no-limit'],
)
async def test_an_allowed_org_is_looked_at_again_after_the_time_the_account_names_within_the_two_bounds(
    ledger, clock, named, waits
):
    """Soon for an org nearly out, seldom for one with plenty; never sooner than the shortest or later than the longest."""
    watch = _watch()
    ledger.spend_allow_seconds.return_value = named
    await watch.verdict('org-1')
    start = clock.now

    assert not watch.due('org-1', start + waits - 0.5)
    assert watch.due('org-1', start + waits)


@pytest.mark.asyncio
async def test_an_account_that_names_no_time_has_its_org_looked_at_again_after_the_shortest_wait(
    ledger, clock, monkeypatch
):
    """An edition that leaves ``spend_allow_seconds`` to the base (a saas build before its half lands, say)."""

    async def unnamed(org_id):
        return await AccountBase.spend_allow_seconds(ai.account.account, org_id)

    monkeypatch.setattr(ai.account.account, 'spend_allow_seconds', unnamed, raising=False)
    watch = _watch()
    assert await watch.verdict('org-1') is None

    # The org runs out right after the read: it is refused once the shortest wait has passed, not minutes later
    ledger.check_spend.return_value = REFUSAL
    clock.advance(CONST_SPEND_ALLOW_SECONDS + 1)

    assert await watch.verdict('org-1') == REFUSAL


@pytest.mark.asyncio
async def test_callers_that_ask_together_share_one_read_of_the_account(ledger, clock):
    watch = _watch()
    asked = asyncio.Event()
    answer = asyncio.Event()

    async def slow(org_id):
        asked.set()
        await answer.wait()
        return None

    ledger.check_spend.side_effect = slow
    callers = [asyncio.ensure_future(watch.verdict('org-1')) for _ in range(4)]
    await asked.wait()
    answer.set()

    assert await asyncio.gather(*callers) == [None, None, None, None]
    assert ledger.check_spend.await_count == 1


@pytest.mark.asyncio
async def test_a_failed_read_reaches_the_caller_and_is_not_remembered(ledger, clock):
    watch = _watch()
    ledger.check_spend.side_effect = RuntimeError('database unavailable')

    with pytest.raises(RuntimeError, match='database unavailable'):
        await watch.verdict('org-1')

    ledger.check_spend.side_effect = None
    assert await watch.verdict('org-1') is None
    assert ledger.check_spend.await_count == 2


# =============================================================================
# AN ORG THAT RUNS OUT
# =============================================================================


@pytest.mark.asyncio
async def test_an_org_that_runs_out_is_stopped_once_and_refused_without_asking_again(ledger, clock):
    stops: list = []
    watch = _watch(stops)
    await watch.verdict('org-1')
    assert stops == []

    clock.advance(CONST_SPEND_ALLOW_MAX_SECONDS)
    ledger.check_spend.return_value = REFUSAL
    for _ in range(3):
        assert await watch.verdict('org-1') == REFUSAL

    assert stops == ['org-1']
    assert ledger.check_spend.await_count == 2
    # A refusal names no time: the account is not asked how long an allow would stand
    assert ledger.spend_allow_seconds.await_count == 1


@pytest.mark.asyncio
async def test_a_refused_org_is_read_again_after_the_shortest_wait_and_a_top_up_admits_it(ledger, clock):
    stops: list = []
    watch = _watch(stops)
    ledger.check_spend.return_value = REFUSAL
    assert await watch.verdict('org-1') == REFUSAL

    # Still refused at its next look: it was stopped already, so it is not stopped again
    clock.advance(CONST_SPEND_ALLOW_SECONDS)
    assert await watch.verdict('org-1') == REFUSAL
    assert stops == ['org-1']

    # Topped up
    clock.advance(CONST_SPEND_ALLOW_SECONDS)
    ledger.check_spend.return_value = None
    assert await watch.verdict('org-1') is None
    assert watch.refusal('org-1') is None

    # Out again later: a new stop
    clock.advance(CONST_SPEND_ALLOW_MAX_SECONDS)
    ledger.check_spend.return_value = REFUSAL
    assert await watch.verdict('org-1') == REFUSAL
    assert stops == ['org-1', 'org-1']


# =============================================================================
# THE SWEEP
# =============================================================================


@pytest.mark.asyncio
async def test_a_sweep_reads_only_the_orgs_that_are_due(ledger, clock):
    watch = _watch()
    ledger.spend_allow_seconds.side_effect = lambda org_id: 10.0 if org_id == 'org-low' else 200.0
    await _swept(watch.sweep(['org-low', 'org-rich']))
    assert ledger.check_spend.await_count == 2

    clock.advance(10)
    await _swept(watch.sweep(['org-low', 'org-rich', 'org-low']))

    assert [call.args for call in ledger.check_spend.await_args_list[2:]] == [('org-low',)]


@pytest.mark.asyncio
async def test_a_sweep_finds_the_org_that_ran_out_and_stops_it(ledger, clock):
    stops: list = []
    watch = _watch(stops)
    await _swept(watch.sweep(['org-1', 'org-2']))

    clock.advance(CONST_SPEND_ALLOW_MAX_SECONDS)
    ledger.check_spend.side_effect = lambda org_id: REFUSAL if org_id == 'org-2' else None
    await _swept(watch.sweep(['org-1', 'org-2']))

    assert stops == ['org-2']
    assert (watch.refusal('org-1'), watch.refusal('org-2')) == (None, REFUSAL)


@pytest.mark.asyncio
async def test_one_orgs_failed_read_does_not_keep_the_sweep_from_the_others(ledger, clock):
    watch = _watch()

    def answer(org_id):
        if org_id == 'org-a':
            raise RuntimeError('database unavailable')
        return None

    ledger.check_spend.side_effect = answer
    await _swept(watch.sweep(['org-a', 'org-b']))

    assert not watch.due('org-b', clock.now)
    # The failed one is due still: the next sweep reads it again
    assert watch.due('org-a', clock.now)


@pytest.mark.asyncio
async def test_a_slow_answer_about_one_org_holds_up_neither_another_org_nor_the_next_sweep(ledger, clock):
    stops: list = []
    watch = _watch(stops)
    answer = asyncio.Event()

    async def check(org_id):
        if org_id == 'org-slow':
            await answer.wait()
            return None
        return REFUSAL

    ledger.check_spend.side_effect = check
    started = watch.sweep(['org-slow', 'org-broke'])
    assert len(started) == 2
    await started[0]  # org-broke: the list is in the orgs' order

    assert stops == ['org-broke'] and not started[1].done()
    # The next sweep starts no second read of the org still being read
    assert watch.sweep(['org-slow', 'org-broke']) == []

    answer.set()
    await started[1]
    assert watch.refusal('org-slow') is None and not watch.due('org-slow', clock.now)


@pytest.mark.asyncio
async def test_an_org_with_no_open_work_is_forgotten_once_its_verdict_is_due(ledger, clock):
    watch = _watch()
    await _swept(watch.sweep(['org-1', 'org-gone']))

    # Not due yet: kept, so a request that arrives for it reads no account
    await _swept(watch.sweep(['org-1']))
    assert not watch.due('org-gone', clock.now)

    clock.advance(CONST_SPEND_ALLOW_MAX_SECONDS)
    await _swept(watch.sweep(['org-1']))
    assert ledger.check_spend.await_count == 3  # org-1 twice, org-gone once
    assert await watch.verdict('org-gone') is None
    assert ledger.check_spend.await_count == 4


# =============================================================================
# THE SERVER'S SWEEP AND STOP
# =============================================================================


@pytest.mark.asyncio
async def test_the_server_sweeps_each_paying_org_once_however_many_controls_it_pays_for(
    catalog, engines, clock, ledger
):
    ts = sharing._server()
    await sharing._start(ts, sharing._pipeline(), user='user-a', org='org-a')
    await sharing._start(ts, sharing._copy(), user='user-a', org='org-a')
    await sharing._start(ts, sharing._pipeline(), user='user-b', org='org-b')

    assert ts._paying_orgs() == {'org-a', 'org-b'}

    ledger.check_spend.reset_mock()
    clock.advance(CONST_SPEND_ALLOW_MAX_SECONDS)
    await _swept(ts.sweep_credit())

    assert sorted(call.args for call in ledger.check_spend.await_args_list) == [('org-a',), ('org-b',)]


@pytest.mark.asyncio
async def test_a_private_engines_owner_org_is_swept_and_its_engine_told_though_it_pays_for_no_control(
    catalog, engines, clock, ledger
):
    """Work a private engine opens itself (a scan, a listener) is its owner's, whoever pays for the control on it."""
    ts = sharing._server()
    control = await sharing._start(ts, sharing._pipeline(), user='user-a', org='org-a', threads=4, args=['--isolated'])
    engine = control.task
    assert not engine.shared and engine.is_live
    # The engine's owner is an org that pays for no live control of this server
    engine.org_id = 'org-owner'
    assert not [held for held in ts._task_control.for_org('org-owner')]

    assert ts._paying_orgs() == {'org-a', 'org-owner'}
    assert ts._engines_paid_by('org-owner') == [engine]


@pytest.mark.asyncio
async def test_an_org_that_runs_out_has_the_engines_of_its_controls_told_and_no_other(
    catalog, engines, clock, ledger, monkeypatch
):
    ts = sharing._server()
    a = await sharing._start(ts, sharing._pipeline(), user='user-a', org='org-a')
    also_a = await sharing._start(ts, sharing._copy(), user='user-a', org='org-a')
    # Its own engine properties, so another engine: org-b's alone
    b = await sharing._start(ts, sharing._pipeline(), user='user-b', org='org-b', threads=4, args=['--isolated'])
    assert a.task is also_a.task and a.task is not b.task
    told: list = []

    async def forget(self):
        told.append(self)
        return True

    monkeypatch.setattr(TaskEngine, 'forget_credit', forget)
    clock.advance(CONST_SPEND_ALLOW_MAX_SECONDS)
    ledger.check_spend.side_effect = lambda org_id: REFUSAL if org_id == 'org-a' else None
    await _swept(ts.sweep_credit())
    await asyncio.gather(*ts._release_tasks)

    # Once, though two of the org's controls run on it
    assert told == [a.task]


@pytest.mark.asyncio
async def test_an_engine_a_control_still_finishes_earlier_requests_on_is_told_too(
    catalog, engines, clock, ledger, monkeypatch
):
    """After a move the control runs on a new engine while the old one drains its open requests: both hold allows."""
    ts = sharing._server()
    control = await sharing._start(ts, sharing._pipeline(), user='user-a', org='org-a')
    other = await sharing._start(ts, sharing._pipeline(), user='user-b', org='org-b', threads=4, args=['--isolated'])
    # The control still finishes requests on the other engine, as after a restart onto a new one
    control.draining.append(SimpleNamespace(engine=other.task))
    told: list = []

    async def forget(self):
        told.append(self)
        return True

    monkeypatch.setattr(TaskEngine, 'forget_credit', forget)
    clock.advance(CONST_SPEND_ALLOW_MAX_SECONDS)
    ledger.check_spend.side_effect = lambda org_id: REFUSAL if org_id == 'org-a' else None
    await _swept(ts.sweep_credit())
    await asyncio.gather(*ts._release_tasks)

    # Each once, in no particular order
    assert len(told) == 2 and set(told) == {control.task, other.task}


@pytest.mark.asyncio
async def test_an_engine_that_could_not_be_told_is_told_again_on_the_next_pass(
    catalog, engines, clock, ledger, monkeypatch
):
    ts = sharing._server()
    control = await sharing._start(ts, sharing._pipeline(), user='user-a', org='org-a')
    answers = [False, True]
    told: list = []

    async def forget(self):
        told.append(self)
        return answers[len(told) - 1]

    monkeypatch.setattr(TaskEngine, 'forget_credit', forget)
    clock.advance(CONST_SPEND_ALLOW_MAX_SECONDS)
    ledger.check_spend.return_value = REFUSAL
    await _swept(ts.sweep_credit())
    await asyncio.gather(*ts._release_tasks)
    assert told == [control.task]

    # Two more passes: the second one delivers it, and the third has nothing left to send
    await _swept(ts.sweep_credit())
    await asyncio.gather(*ts._release_tasks)
    await _swept(ts.sweep_credit())
    await asyncio.gather(*ts._release_tasks)

    assert told == [control.task, control.task]


@pytest.mark.asyncio
async def test_a_running_engine_is_sent_the_stop_frame_and_one_that_is_not_running_is_sent_nothing(
    catalog, engines, monkeypatch
):
    ts = sharing._server()
    control = await sharing._start(ts, sharing._pipeline(), user='user-a', org='org-a')
    engine = control.task
    sent: list = []

    async def send(self, request, **_kwargs):
        sent.append(request)
        return {'body': {}}

    monkeypatch.setattr(TaskEngine, '_send_data', send)

    assert await engine.forget_credit() is True
    assert sent == [{'command': CONST_SPEND_STOP_COMMAND, 'arguments': {}}]

    engine.state = EngineState.STOPPED
    assert await engine.forget_credit() is True
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_a_stop_frame_the_engine_did_not_take_is_reported_not_raised(catalog, engines, monkeypatch):
    ts = sharing._server()
    control = await sharing._start(ts, sharing._pipeline(), user='user-a', org='org-a')

    async def send(self, request, **_kwargs):
        raise RuntimeError('the data channel is closed')

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    control.task.debug_message = MagicMock()

    assert await control.task.forget_credit() is False


@pytest.mark.asyncio
async def test_a_stop_frame_the_task_never_answers_is_given_up_and_reported(catalog, engines, monkeypatch):
    """The connection stays open and the task says nothing: the wait ends, so the server can send the frame again.

    The wait is set to nothing, so it ends at once whatever the clock says, and the send is given up.
    """
    ts = sharing._server()
    control = await sharing._start(ts, sharing._pipeline(), user='user-a', org='org-a')
    answered: list = []

    async def send(self, request, **_kwargs):
        # The task's answer never comes
        await asyncio.Event().wait()
        answered.append(request)

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    monkeypatch.setattr(task_engine_module, 'CONST_SPEND_STOP_TIMEOUT', 0)
    control.task.debug_message = MagicMock()

    assert await control.task.forget_credit() is False
    assert answered == []
    control.task.debug_message.assert_called_once()
