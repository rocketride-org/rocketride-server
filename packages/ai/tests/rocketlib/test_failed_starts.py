"""A node start that failed a request is marked where it failed (``filters._note_failed_start``, ``take_failed_start``)."""

import sys
import threading

import pytest
from rocketlib import APERR, CredentialRefused, Ec, filters
from rocketlib.filters import IGlobalBase, take_failed_start

from tests.lines_run import lines_run


@pytest.fixture(autouse=True)
def _no_marks():
    filters._FAILED_STARTS.clear()
    yield
    filters._FAILED_STARTS.clear()


def _fail(failure, *, request='cid-1', hook='beginGlobal', node='db_1'):
    """One node whose ``hook`` raises ``failure`` for ``request``, as the engine builds it."""

    def raises(self):
        raise failure

    made = type('_Node', (IGlobalBase,), {hook: raises})()
    made._rr_node, made._rr_binding = node, request
    with pytest.raises(type(failure)):
        getattr(made, hook)()


@pytest.mark.parametrize(
    'failure, words',
    [
        (RuntimeError('no such host'), 'no such host'),
        # The engine answers with an APERR's message alone, not with how Python prints it
        (APERR(Ec.InvalidParam, 'no model given'), 'no model given'),
    ],
)
def test_a_start_that_failed_a_request_is_told_once(failure, words):
    """F3. The mark names the node and its error, and goes with the request it was made for."""
    _fail(failure)
    assert take_failed_start('cid-2', words) is None
    assert take_failed_start('cid-1', f'{words} at node.py:12') == {'node': 'db_1', 'text': words}
    assert take_failed_start('cid-1', words) is None


@pytest.mark.parametrize(
    'failure, answer, told',
    [
        # As the engine answers: its code, the node's words, where it was raised. A result gives the words alone
        (AssertionError(), 'Exception:  at (/n/IGlobal.py:41)', True),
        (AssertionError(), 'Exception: the prompt is too long at (/n/x.py:2)', False),
        (KeyError(1), 'Exception: 1 at (/n/IGlobal.py:41)', True),
        (KeyError(1), 'Exception: the prompt is too long at (/n/x.py:21)', False),
        (KeyError(1), 'Exception: the server answered 415 at (/n/x.py:2)', False),
        (RuntimeError('refused\n\tIs it "up"?'), 'Exception: refused\n\tIs it "up"? at (/n/x (1).py:41)', True),
        (RuntimeError('refused\n\tIs it "up"?'), {'message': 'refused\n\tIs it "up"?', 'code': 19}, True),
        (RuntimeError('refused'), {'message': 'the prompt is too long', 'code': 19}, False),
        # Words that name a place themselves
        (
            RuntimeError('no such model at (m.cpp:211); use m2'),
            'Exception: no such model at (m.cpp:211); use m2 at (/n/x.py:4)',
            True,
        ),
        (RuntimeError('refused at (db.example)'), 'Exception: refused at (db.example) at (/n/x.py:4)', True),
        (RuntimeError('refused at (db.example)'), 'Exception: refused at (db.other) at (/n/x.py:4)', False),
        (RuntimeError('host'), 'Exception: hosts, ghost, no such host at (/n/x.py:4)', True),
        (RuntimeError('host'), 'Exception: hosts, ghost, a_host at (/n/x.py:4)', False),
        # An agent that gives up over it, in words of its own
        (RuntimeError('no such host'), 'Exception: the tool failed: no such host, giving up at (/n/a.py:9)', True),
        # An error of the engine's own inside the start
        (RuntimeError('InvalidParam: no such node at (a.cpp:211)'), {'message': 'no such node'}, True),
        (RuntimeError('InvalidParam: no such node at (a.cpp:211)'), 'InvalidParam: no such node at (a.cpp:211)', True),
    ],
)
def test_the_answer_is_compared_in_the_words_the_engine_gives_it(failure, answer, told):
    """F3. The same error in each form it reaches the caller in, and no other error that happens to hold its letters."""
    _fail(failure)
    assert bool(take_failed_start('cid-1', answer)) is told


@pytest.mark.full
@pytest.mark.parametrize(
    'text, said, told',
    [
        (' at (' * 200_000, ' at (' * 200_000, True),
        # Found at every place, and a part of a longer word at each
        ('a' * 400_000, 'a' * 800_000, False),
        ('a-' + 'aa-' * 130_000, 'aa-' * 260_000, False),
    ],
    ids=['places', 'one letter', 'a pattern'],
)
def test_a_long_error_is_compared_at_once(text, said, told):
    """
    It runs on the engine's event loop: one search for the whole text, never a look at each place it begins.

    The work is counted, not timed: the lines of the comparison that run are as many for a text a thousand times
    shorter. The searches themselves are Python's own, which take time in step with the text.
    """
    counts = []
    for cut in (1000, 100):
        short, answer = text[: len(text) // cut], said[: len(said) // cut]
        counts.append(
            lines_run(filters._is_said, lambda: filters._is_said(short, f'Exception: {answer} at (/n/x.py:4)'))[1]
        )
    assert counts[0] == counts[1], counts
    _fail(RuntimeError(text))
    told_now, lines = lines_run(
        filters._is_said, lambda: take_failed_start('cid-1', f'Exception: {said} at (/n/x.py:4)')
    )
    assert bool(told_now) is told and lines == counts[0], (lines, counts)


def test_the_start_that_failed_the_request_is_found_among_several():
    """F3. An agent tries one tool, then another, and gives up over the first."""
    _fail(RuntimeError('no such host'), node='db_1')
    _fail(RuntimeError('no such model'), node='llm_1')
    assert take_failed_start('cid-1', 'no such host') == {'node': 'db_1', 'text': 'no such host'}
    assert not filters._FAILED_STARTS


class _Unreadable(Exception):
    def __str__(self):
        raise ValueError('no words')


def _its_own_cause():
    failure = RuntimeError('down')
    failure.__cause__ = failure
    return failure


@pytest.mark.parametrize('failure', [_Unreadable(), _its_own_cause()], ids=['unreadable', 'its own cause'])
def test_the_mark_never_changes_what_the_node_raised(failure):
    """F5. Nor does it keep the pools of the node from being closed."""
    closed = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(filters, '_close_pools', lambda *_, **__: closed.append(1))
        _fail(failure)
    assert closed


def test_starts_that_fail_on_many_threads_keep_their_own_errors():
    """F5. Each raises its own, also while the oldest marks make room."""
    wrong, interval = [], sys.getswitchinterval()

    def starts(thread):
        for n in range(2000):
            try:
                _fail(RuntimeError('down'), request=f'cid-{thread}-{n}')
            except BaseException as error:
                wrong.append(error)

    sys.setswitchinterval(1e-6)
    try:
        threads = [threading.Thread(target=starts, args=(n,)) for n in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        sys.setswitchinterval(interval)
    assert not wrong and len(filters._FAILED_STARTS) == 256


def test_a_request_that_failed_of_something_else_carries_no_mark():
    """F3. A node may ask for another, and go on without it: that start is not what failed the request."""
    _fail(RuntimeError('no such host'))
    assert take_failed_start('cid-1', 'the prompt is too long') is None


def test_a_refused_connection_is_no_failed_start():
    """F5. A caller who may not use the connection, or has none, is told so; nothing is wrong with the pipe."""
    refused = CredentialRefused('not_declared', 'no connection')
    _fail(refused)
    assert take_failed_start('cid-1', str(refused)) is None
    wrapped = RuntimeError('could not connect')
    wrapped.__cause__ = refused
    _fail(wrapped)
    assert take_failed_start('cid-1', 'could not connect') is None


def _raised_while_a_refusal_was_handled():
    """The node handles the refusal and raises with another error as the cause: the refusal is only the context."""
    try:
        raise CredentialRefused('not_declared', 'no connection')
    except CredentialRefused:
        try:
            raise RuntimeError('could not connect') from ValueError('fallback failed')
        except RuntimeError as failure:
            return failure


def test_a_failure_raised_while_a_refusal_was_handled_is_no_failed_start():
    """F5. The refusal is in the context, another error is the cause: both links are followed."""
    failure = _raised_while_a_refusal_was_handled()
    assert isinstance(failure.__cause__, ValueError) and isinstance(failure.__context__, CredentialRefused)
    _fail(failure)
    assert take_failed_start('cid-1', 'could not connect') is None
    # The same chain without the refusal is a failed start
    failure.__context__ = None
    _fail(failure)
    assert take_failed_start('cid-1', 'could not connect') is not None


@pytest.mark.parametrize('how', [{'request': None}, {'hook': 'endGlobal'}])
def test_a_start_for_no_request_and_an_end_are_not_marked(how):
    """F3. A start that fails the whole engine is recorded by the engine's end, as before."""
    _fail(RuntimeError('no such host'), **how)
    assert not filters._FAILED_STARTS


def test_marks_nobody_asks_for_do_not_pile_up():
    """A request that never answers leaves its mark; the oldest go."""
    for n in range(300):
        _fail(RuntimeError('down'), request=f'cid-{n}')
    assert len(filters._FAILED_STARTS) == 256 and take_failed_start('cid-299', 'down')
