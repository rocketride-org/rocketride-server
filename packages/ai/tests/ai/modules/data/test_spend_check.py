# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
require_credit is the engine's pipe gate on a hosted task.

It asks EaaS ``spend.check`` over the task channel and turns a refusal into
OutOfCreditsError, or into SubscriptionRequiredError when the answer names
that code (plan 8.4); an allowed answer stands for as long as it says
(``validFor``), CONST_SPEND_ALLOW_SECONDS when it names no time.
When EaaS says an org ran out (``rrext_spend_stop``) the task forgets every
allow, so each unit's next pipe asks again.
"""

from __future__ import annotations

import sys
import threading
import time
from unittest.mock import MagicMock

import pytest

import ai.modules.data.data_server as data_server
from ai.account.base import OutOfCreditsError, SubscriptionRequiredError
from ai.constants import CONST_BILLING_UNAVAILABLE
from ai.modules.data.channel import ChannelError, ChannelReply, ChannelUnavailable

REFUSAL = 'Out of credits'


class _Channel:
    """Answers spend.check with ``refusal`` (named by ``code`` when set), or raises ``error``."""

    def __init__(self):
        self.refusal = None
        self.code = None
        self.error = None
        self.valid_for = None
        self.asked = []
        # Called while a question is out, before its answer: what happens in the task meanwhile
        self.meanwhile = None

    def request_sync(self, command, arguments=None, *, timeout):
        self.asked.append(command)
        self.arguments = arguments
        if self.meanwhile:
            self.meanwhile()
        if self.error:
            raise self.error
        body = {'refusal': self.refusal}
        if self.code:
            body['code'] = self.code
        if self.valid_for is not None and not self.refusal:
            body['validFor'] = self.valid_for
        return ChannelReply(body=body)


@pytest.fixture
def channel(monkeypatch):
    """A channel to EaaS, and no cached "allowed" answer."""
    fake = _Channel()
    monkeypatch.setattr(data_server, 'task_channel', fake)
    monkeypatch.setattr(data_server, '_allowed_until', 0.0)
    monkeypatch.setattr(data_server, '_allowed_units', {})
    monkeypatch.setattr(data_server, '_asking', {})
    monkeypatch.setattr(data_server, '_stops', 0)
    return fake


def test_a_refusal_from_eaas_refuses_the_pipe(channel):
    channel.refusal = REFUSAL

    with pytest.raises(OutOfCreditsError, match=REFUSAL) as refused:
        data_server.require_credit()

    assert refused.value.code == 'OUT_OF_CREDITS'
    assert channel.asked == ['spend.check']


def test_no_refusal_lets_the_pipe_through(channel):
    data_server.require_credit()

    assert channel.asked == ['spend.check']


@pytest.mark.parametrize(
    'error, reason',
    [
        (ChannelUnavailable('the engine has not connected'), 'the engine has not connected'),
        (ChannelError('spend.check', 'timeout'), 'timeout'),
        (ChannelError('spend.check', CONST_BILLING_UNAVAILABLE), CONST_BILLING_UNAVAILABLE),
    ],
    ids=['not-connected', 'timeout', 'billing-unavailable'],
)
def test_no_answer_refuses_the_pipe_with_the_reason(channel, error, reason):
    channel.error = error

    with pytest.raises(RuntimeError) as refused:
        data_server.require_credit()

    assert str(refused.value) == f'No credit check answered: {reason}'


@pytest.mark.parametrize(
    ('flags', 'hosted'),
    [(['--hosted'], True), ([], False), (['--shared-host'], False)],
)
def test_only_a_hosted_task_makes_require_credit_the_pipe_gate(monkeypatch, flags, hosted):
    """The engine's one setPipeGate call is made at the data server's start: the credit gate when hosted, None otherwise."""
    set_gate = MagicMock()
    monkeypatch.setattr(data_server.engLib, 'setPipeGate', set_gate)
    monkeypatch.setattr(sys, 'argv', ['node.py', *flags])

    data_server.DataServer(server=MagicMock())

    assert set_gate.call_args_list == [((data_server.require_credit if hosted else None,),)]


def test_an_allowed_answer_stands_for_the_window(channel):
    data_server.require_credit()
    data_server.require_credit()

    assert len(channel.asked) == 1


def test_an_expired_window_asks_again(channel, monkeypatch):
    monkeypatch.setattr(data_server, 'CONST_SPEND_ALLOW_SECONDS', 0.0)

    data_server.require_credit()
    data_server.require_credit()

    assert len(channel.asked) == 2


def test_an_allow_stands_for_as_long_as_the_answer_says(channel, monkeypatch):
    """The server names the window with each allow: the gate asks again when THAT time is over, not five seconds on."""
    clock = [1000.0]
    monkeypatch.setattr(data_server.time, 'monotonic', lambda: clock[0])
    channel.valid_for = 120.0

    data_server.require_credit()
    clock[0] += 119.0
    data_server.require_credit()
    assert len(channel.asked) == 1

    # The window is over: asked again, and the new answer's own time is the one that stands
    clock[0] += 2.0
    channel.valid_for = 7.0
    data_server.require_credit()
    clock[0] += 6.0
    data_server.require_credit()
    assert len(channel.asked) == 2
    clock[0] += 2.0
    data_server.require_credit()
    assert len(channel.asked) == 3


def test_an_allow_that_names_no_time_stands_for_the_shortest_window(channel, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(data_server.time, 'monotonic', lambda: clock[0])

    data_server.require_credit()
    clock[0] += data_server.CONST_SPEND_ALLOW_SECONDS - 0.5
    data_server.require_credit()
    assert len(channel.asked) == 1
    clock[0] += 1.0
    data_server.require_credit()
    assert len(channel.asked) == 2


def test_a_late_answer_opens_the_pipe_on_a_recent_allow_and_asks_again_next_time(channel, monkeypatch):
    """A busy server's late answer is not a refusal: the unit was allowed, and the next pipe asks again."""
    clock = [1000.0]
    monkeypatch.setattr(data_server.time, 'monotonic', lambda: clock[0])
    data_server.require_credit()
    clock[0] += data_server.CONST_SPEND_ALLOW_SECONDS + 1.0
    channel.error = ChannelError('spend.check', 'timeout')

    data_server.require_credit()
    data_server.require_credit()

    # Each pipe asked: the old allow was not renewed by the answers that never came
    assert len(channel.asked) == 3


def test_a_late_answer_refuses_a_unit_that_was_never_allowed_even_right_after_boot(channel, monkeypatch):
    """The clock is still under the grace (a minute after boot on Linux): no allow at all is not an allow at 0."""
    monkeypatch.setattr(data_server.time, 'monotonic', lambda: 10.0)
    channel.error = ChannelError('spend.check', 'timeout')

    with pytest.raises(RuntimeError) as refused:
        data_server.require_credit()

    assert str(refused.value) == 'No credit check answered: timeout'


def test_a_late_answer_refuses_the_pipe_once_the_last_allow_is_too_old(channel, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(data_server.time, 'monotonic', lambda: clock[0])
    data_server.require_credit()
    clock[0] += data_server.CONST_SPEND_ALLOW_SECONDS + data_server.CONST_SPEND_LATE_GRACE_SECONDS + 1.0
    channel.error = ChannelError('spend.check', 'timeout')

    with pytest.raises(RuntimeError) as refused:
        data_server.require_credit()

    assert str(refused.value) == 'No credit check answered: timeout'


@pytest.mark.parametrize(
    'error',
    [ChannelUnavailable('the engine has not connected'), ChannelError('spend.check', CONST_BILLING_UNAVAILABLE)],
    ids=['not-connected', 'billing-unavailable'],
)
def test_only_a_late_answer_opens_the_pipe_on_a_recent_allow(channel, monkeypatch, error):
    """No channel, or a ledger that could not be read, is not a late answer: the pipe is refused as before."""
    clock = [1000.0]
    monkeypatch.setattr(data_server.time, 'monotonic', lambda: clock[0])
    data_server.require_credit()
    clock[0] += data_server.CONST_SPEND_ALLOW_SECONDS + 1.0
    channel.error = error

    with pytest.raises(RuntimeError):
        data_server.require_credit()


def test_an_out_of_credit_answer_refuses_the_pipe_whatever_was_allowed_before(channel, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(data_server.time, 'monotonic', lambda: clock[0])
    data_server.require_credit()
    clock[0] += data_server.CONST_SPEND_ALLOW_SECONDS + 1.0
    channel.refusal = 'Out of credits'

    with pytest.raises(OutOfCreditsError):
        data_server.require_credit()


def test_a_refusal_is_asked_again_every_time(channel):
    channel.refusal = REFUSAL
    for _ in range(2):
        with pytest.raises(OutOfCreditsError):
            data_server.require_credit()

    assert len(channel.asked) == 2


def test_pipes_opened_together_ask_once_and_all_wait_for_the_answer(channel):
    answered = threading.Event()
    real = channel.request_sync

    def slow(command, arguments=None, *, timeout):
        time.sleep(0.05)
        reply = real(command, arguments, timeout=timeout)
        answered.set()
        return reply

    channel.request_sync = slow
    errors = []

    def check():
        try:
            data_server.require_credit()
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=check) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)

    assert not any(thread.is_alive() for thread in threads) and errors == []
    assert answered.is_set() and len(channel.asked) == 1


def test_one_paying_units_question_does_not_hold_up_another_units_pipe(channel):
    """A shared engine serves many controls: while one's question is out, another's pipe asks and opens."""
    from ai.modules.data.caller_context import set_pending_caller

    first_is_out, let_first_go = threading.Event(), threading.Event()
    order = []
    real = channel.request_sync

    def request(command, arguments=None, *, timeout):
        who = arguments['caller']['userId']
        order.append(f'asked for {who}')
        if who == 'slow':
            first_is_out.set()
            # A long hang guard only: the test lets it go itself
            assert let_first_go.wait(30)
        reply = real(command, arguments, timeout=timeout)
        order.append(f'answered for {who}')
        return reply

    channel.request_sync = request
    errors = []

    def open_pipe(user, control):
        try:
            set_pending_caller(
                {
                    'userId': user,
                    'orgId': 'org-1',
                    'address': 'acme.docBrain.chat',
                    'rung': 'team',
                    'controlId': control,
                }
            )
            data_server.require_credit()
            order.append(f'opened for {user}')
        except Exception as e:
            errors.append(e)
        finally:
            set_pending_caller(None)

    slow = threading.Thread(target=open_pipe, args=('slow', 'control-1'))
    slow.start()
    assert first_is_out.wait(30)
    quick = threading.Thread(target=open_pipe, args=('quick', 'control-2'))
    quick.start()
    quick.join(30)
    opened_while_the_first_was_out = list(order)
    let_first_go.set()
    slow.join(30)

    assert errors == [] and not quick.is_alive() and not slow.is_alive()
    assert opened_while_the_first_was_out == [
        'asked for slow',
        'asked for quick',
        'answered for quick',
        'opened for quick',
    ]
    assert order[-2:] == ['answered for slow', 'opened for slow']


def test_the_allows_of_units_whose_window_has_passed_are_dropped_and_no_lock_is_kept(channel, monkeypatch):
    """The allows are the ones of the last window, and a lock lives only while a pipe is asking: not one per control ever served."""
    from ai.modules.data.caller_context import set_pending_caller

    clock = [1000.0]
    monkeypatch.setattr(data_server.time, 'monotonic', lambda: clock[0])
    try:
        for number in range(5):
            set_pending_caller(
                {
                    'userId': 'u',
                    'orgId': 'org-1',
                    'address': 'acme.docBrain.chat',
                    'rung': 'team',
                    'controlId': f'control-{number}',
                }
            )
            data_server.require_credit()
            # Past the window AND the time its allow could still answer for a late one
            clock[0] += data_server.CONST_SPEND_ALLOW_SECONDS + data_server.CONST_SPEND_LATE_GRACE_SECONDS + 1.0
    finally:
        set_pending_caller(None)

    assert len(data_server._allowed_units) == 1 and data_server._asking == {}


def test_a_units_lock_is_there_while_its_question_is_out_and_gone_after(channel):
    during = []
    channel.meanwhile = lambda: during.append({unit: asking.borrowers for unit, asking in data_server._asking.items()})

    data_server.require_credit()

    assert during == [{None: 1}] and data_server._asking == {}


@pytest.mark.parametrize('outcome', ['refused', 'unanswered', 'stopped'])
def test_no_lock_is_kept_for_a_unit_that_was_refused_never_answered_or_told_to_forget(channel, outcome):
    """None of the three leaves an allow behind, and none may leave the unit's lock behind either."""
    if outcome == 'refused':
        channel.refusal = REFUSAL
    elif outcome == 'unanswered':
        channel.error = ChannelUnavailable('the engine has not connected')
    else:
        channel.meanwhile = data_server.forget_allows

    if outcome == 'stopped':
        data_server.require_credit()
    else:
        with pytest.raises((OutOfCreditsError, RuntimeError)):
            data_server.require_credit()

    assert data_server._asking == {} and data_server._allowed_units == {}


def test_a_refusal_ends_the_allow_so_a_late_answer_after_it_opens_nothing(channel, monkeypatch):
    """Allowed, then refused, then an answer that never comes: the allow from before the refusal does not open the pipe."""
    clock = [1000.0]
    monkeypatch.setattr(data_server.time, 'monotonic', lambda: clock[0])
    data_server.require_credit()
    clock[0] += data_server.CONST_SPEND_ALLOW_SECONDS + 1.0
    channel.refusal = REFUSAL
    with pytest.raises(OutOfCreditsError):
        data_server.require_credit()

    channel.refusal = None
    channel.error = ChannelError('spend.check', 'timeout')
    with pytest.raises(RuntimeError) as refused:
        data_server.require_credit()

    assert str(refused.value) == 'No credit check answered: timeout'


# ---------------------------------------------------------------------------
# The caller's paying unit (plan 8.3, P9)
# ---------------------------------------------------------------------------


def test_the_gate_names_the_bindings_caller_and_remembers_the_allow_per_paying_unit(channel):
    """The data path names the caller before getPipe; the question carries it; an allow is per (org, address)."""
    from ai.modules.data.caller_context import set_pending_caller

    caller_a = {
        'userId': 'u-a',
        'orgId': 'org-a',
        'address': 'acme.docBrain.chat',
        'rung': 'team',
        'correlationId': 'c' * 32,
        'env': {'x': 1},
    }
    caller_b = {'userId': 'u-b', 'orgId': 'org-b', 'address': 'acme.docBrain.chat', 'rung': 'team'}
    try:
        set_pending_caller(caller_a)
        data_server.require_credit()
        # The binding's request id rides the question (EaaS finds its control
        # by it, plan 8.4); the environment never does
        assert channel.arguments == {
            'caller': {
                'userId': 'u-a',
                'orgId': 'org-a',
                'address': 'acme.docBrain.chat',
                'rung': 'team',
                'correlationId': 'c' * 32,
            }
        }
        # The same paying unit within the window: not asked again
        data_server.require_credit()
        assert channel.asked == ['spend.check']
        # Another caller's org on the same engine: asked
        set_pending_caller(caller_b)
        data_server.require_credit()
        assert channel.asked == ['spend.check', 'spend.check'] and channel.arguments['caller']['orgId'] == 'org-b'
        # A binding the engine opens itself (no caller) has its own allow
        set_pending_caller(None)
        data_server.require_credit()
        assert len(channel.asked) == 3 and channel.arguments is None
    finally:
        set_pending_caller(None)


def test_the_table_of_allows_holds_only_the_allows_of_the_last_window(channel, monkeypatch):
    """R525 (CodeRabbit AZoMF): an allow is remembered per control, so expired allows are forgotten as a new one is added.

    Two controls are allowed at t=0; past the window a third is: only the
    third is left, and the table never holds a control served longer ago.
    """
    from ai.modules.data.caller_context import set_pending_caller

    clock = [100.0]
    monkeypatch.setattr(data_server.time, 'monotonic', lambda: clock[0])
    stamp = {'userId': 'u-a', 'orgId': 'org-a', 'address': 'acme.docBrain.chat', 'rung': 'public'}
    try:
        for control in ('c-1', 'c-2'):
            set_pending_caller({**stamp, 'controlId': control, 'correlationId': control * 16})
            data_server.require_credit()
        assert len(data_server._allowed_units) == 2
        clock[0] += data_server.CONST_SPEND_ALLOW_SECONDS + data_server.CONST_SPEND_LATE_GRACE_SECONDS + 1.0
        set_pending_caller({**stamp, 'controlId': 'c-3', 'correlationId': 'c3' * 16})
        data_server.require_credit()
        assert list(data_server._allowed_units) == [('org-a', 'acme.docBrain.chat', 'c-3')]
    finally:
        set_pending_caller(None)


def test_an_allow_for_one_control_never_answers_for_another_with_the_same_org_and_address(channel):
    """R525: EaaS checks the org a binding's control pays from, which the caller's orgId does not name.

    Two controls on one shared engine carry the same orgId and address (a
    caller who switched active org holds a control that still pays its old
    org; another caller's control pays that org): each is asked, and the
    allow is remembered for its own control only.
    """
    from ai.modules.data.caller_context import set_pending_caller

    stamp = {'userId': 'u-a', 'orgId': 'org-a', 'address': 'acme.docBrain.chat', 'rung': 'public'}
    try:
        set_pending_caller({**stamp, 'controlId': 'control-pays-b', 'correlationId': 'c' * 32})
        data_server.require_credit()
        set_pending_caller({**stamp, 'controlId': 'control-pays-a', 'correlationId': 'd' * 32})
        data_server.require_credit()
        assert channel.asked == ['spend.check', 'spend.check']
        # Each control's own allow still stands for its window
        data_server.require_credit()
        set_pending_caller({**stamp, 'controlId': 'control-pays-b', 'correlationId': 'e' * 32})
        data_server.require_credit()
        assert channel.asked == ['spend.check', 'spend.check']
    finally:
        set_pending_caller(None)


# ---------------------------------------------------------------------------
# The subscription to a paid listing (plan 8.4, the engine-side backstop)
# ---------------------------------------------------------------------------


def test_a_refusal_naming_subscription_required_refuses_the_pipe_with_that_code(channel):
    """EaaS names the refusal; the gate raises it as itself, never as out of credit."""
    from ai.modules.data.caller_context import set_pending_caller

    channel.refusal = 'acme.docBrain needs a subscription'
    channel.code = 'SUBSCRIPTION_REQUIRED'
    try:
        set_pending_caller({'userId': 'u-a', 'orgId': 'org-b', 'address': 'acme.docBrain.chat', 'rung': 'public'})
        with pytest.raises(SubscriptionRequiredError, match='needs a subscription') as refused:
            data_server.require_credit()
    finally:
        set_pending_caller(None)

    assert refused.value.code == 'SUBSCRIPTION_REQUIRED'
    assert refused.value.address == 'acme.docBrain.chat'


def test_a_subscription_refusal_is_asked_again_every_time(channel):
    """A refusal is never remembered: the caller who subscribes is admitted on the next open."""
    channel.refusal = 'needs a subscription'
    channel.code = 'SUBSCRIPTION_REQUIRED'
    for _ in range(2):
        with pytest.raises(SubscriptionRequiredError):
            data_server.require_credit()
    channel.refusal = None
    channel.code = None
    data_server.require_credit()

    assert len(channel.asked) == 3


# =============================================================================
# EAAS SAYS AN ORG RAN OUT
# =============================================================================


def test_a_stop_from_eaas_makes_the_next_pipe_of_every_unit_ask_again(channel):
    """EaaS does not say which unit ran out: each one asks, and is allowed or refused by the answer it gets."""
    from ai.modules.data.caller_context import set_pending_caller

    channel.valid_for = 300.0
    callers = [
        {'orgId': 'org-a', 'address': 'acme.docBrain.chat', 'controlId': 'c-1'},
        {'orgId': 'org-b', 'address': 'acme.docBrain.chat', 'controlId': 'c-2'},
        None,  # a binding without a caller: the engine owner's
    ]

    def open_each():
        try:
            for caller in callers:
                set_pending_caller(caller)
                data_server.require_credit()
        finally:
            set_pending_caller(None)

    open_each()
    open_each()
    assert len(channel.asked) == 3

    data_server.forget_allows()

    open_each()
    open_each()
    assert len(channel.asked) == 6


def test_after_a_stop_the_unit_that_ran_out_is_refused_by_the_answer_it_gets(channel):
    channel.valid_for = 300.0
    data_server.require_credit()
    data_server.forget_allows()
    channel.refusal = REFUSAL

    with pytest.raises(OutOfCreditsError):
        data_server.require_credit()


def test_after_a_stop_a_late_answer_opens_no_pipe(channel, monkeypatch):
    """The grace for a late answer rests on a recent allow, and the stop left none."""
    clock = [1000.0]
    monkeypatch.setattr(data_server.time, 'monotonic', lambda: clock[0])
    data_server.require_credit()
    data_server.forget_allows()
    clock[0] += 1.0
    channel.error = ChannelError('spend.check', 'timeout')

    with pytest.raises(RuntimeError) as refused:
        data_server.require_credit()

    assert str(refused.value) == 'No credit check answered: timeout'


@pytest.mark.asyncio
async def test_the_stop_frame_forgets_the_allows_and_answers_eaas(channel):
    """rrext_spend_stop on the task's data connection: the allows are gone and the frame is answered."""
    from ai.constants import CONST_SPEND_STOP_COMMAND
    from ai.modules.data.data_conn import DataConn

    channel.valid_for = 300.0
    data_server.require_credit()
    conn = DataConn(server=MagicMock(), transport=MagicMock())
    request = {'type': 'request', 'seq': 7, 'command': CONST_SPEND_STOP_COMMAND, 'arguments': {}}

    response = await getattr(conn, f'on_{CONST_SPEND_STOP_COMMAND}')(request)

    assert response['success'] is True and response['request_seq'] == 7
    data_server.require_credit()
    assert len(channel.asked) == 2


def test_an_allow_answered_from_before_a_stop_opens_its_pipe_and_is_not_kept(channel):
    """The stop arrived while the question was out: the answer is older than it, so the next pipe asks again."""
    channel.valid_for = 300.0
    channel.meanwhile = data_server.forget_allows

    data_server.require_credit()

    channel.meanwhile = None
    data_server.require_credit()
    data_server.require_credit()
    assert len(channel.asked) == 2


def test_a_stop_while_the_question_is_out_leaves_no_grace_for_its_late_answer(channel, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(data_server.time, 'monotonic', lambda: clock[0])
    data_server.require_credit()
    clock[0] += data_server.CONST_SPEND_ALLOW_SECONDS + 1.0
    channel.meanwhile = data_server.forget_allows
    channel.error = ChannelError('spend.check', 'timeout')

    with pytest.raises(RuntimeError) as refused:
        data_server.require_credit()

    assert str(refused.value) == 'No credit check answered: timeout'
