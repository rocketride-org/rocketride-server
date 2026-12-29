# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The job helper and the waits, on a fake clock.

A job that finishes after hours with no time limit; a provider failure carrying its message, sanitized; a
provider unreachable for 3 minutes failing the item with our own sentence; one that recovers inside 3
minutes; a cancel inside the wait calling the provider's cancel and the node's hook; status events at the
interval.

Run with::

    pytest packages/ai/tests/ai/common/media/test_media_job.py -v
"""

from __future__ import annotations

import threading

import httpx
import pytest

from ai.common.media import (
    STATUS_EVENT,
    UNREACHABLE_LIMIT,
    UNREACHABLE_RETRY,
    JobState,
    MediaCancelled,
    MediaJob,
    MediaJobFailed,
    ProviderUnreachable,
)
from ai.common.util import ExplainedError

from ._script_node import make_node
from .media_fakes import FakeClock

#: A key a provider's message echoes; it must reach no exception the job raises.
KEY = 'sk-abcdefghijklmnopqrstuvwxyz0123'  # gitleaks:allow


def _job(clock: FakeClock, *, cancelled=False, interval=5.0):
    """A job on a fake clock, for a node on fakes."""
    node = make_node(lambda q, job: iter([]), cancelled=cancelled)
    return node, MediaJob(node, 'video', interval=interval, clock=clock, sleep=clock.sleep)


def _events(node):
    return [data for kind, data in node.instance.events if kind == STATUS_EVENT]


def test_wait_sends_status_events_at_the_interval():
    clock = FakeClock()
    node, job = _job(clock, interval=5.0)

    job.wait(20.0)

    times = [event['elapsed'] for event in _events(node)]
    assert times == [0.2, 5.2, 10.2, 15.2] or times == [0.3, 5.3, 10.3, 15.3]
    assert all(b - a >= 5.0 - 1e-9 for a, b in zip(times, times[1:]))
    assert all(event['message'] and event['kind'] == 'video' for event in _events(node))


def test_a_job_that_works_for_hours_finishes_with_no_time_limit():
    clock = FakeClock()
    node, job = _job(clock)
    polls = {'n': 0}

    def status(handle):
        polls['n'] += 1
        return JobState('working', step=polls['n']) if clock.now < 4 * 3600 else JobState('done')

    result = job.run_job(lambda: 'job-1', status, lambda handle: f'{handle}-output', poll_interval=30.0)

    assert result == 'job-1-output'
    assert clock.now >= 4 * 3600
    assert polls['n'] > 400
    assert _events(node)  # it kept saying it was alive


def test_a_queued_job_says_queued_then_generating_with_its_queue_position():
    clock = FakeClock()
    node, job = _job(clock)
    states = iter([JobState('queued', extra={'queuePosition': 3}), JobState('working'), JobState('done')])

    job.run_job(lambda: 'h', lambda handle: next(states), lambda handle: b'bytes')

    statuses = [(e['status'], e.get('queuePosition')) for e in _events(node)]
    assert ('queued', 3) in statuses and any(s == 'generating' for s, _ in statuses)


def test_the_providers_failure_fails_the_item_with_its_message_sanitized():
    """A job the provider failed is a MediaJobFailed, not our own sentence: its message is the provider's, sanitized."""
    clock = FakeClock()
    _, job = _job(clock)

    with pytest.raises(MediaJobFailed) as failed:
        job.run_job(
            lambda: 'h',
            lambda handle: JobState('failed', f'content policy: the prompt was refused for key {KEY}'),
            lambda h: None,
        )

    assert not isinstance(failed.value, ExplainedError)
    assert 'content policy: the prompt was refused' in str(failed.value)
    assert KEY not in str(failed.value), str(failed.value)


def test_the_provider_cancelling_the_job_fails_the_item():
    clock = FakeClock()
    _, job = _job(clock)

    with pytest.raises(MediaJobFailed) as failed:
        job.run_job(lambda: 'h', lambda handle: 'cancelled', lambda h: None)

    assert 'cancelled' in str(failed.value)


def test_three_minutes_unreachable_fails_the_item_after_retrying_every_fifteen_seconds():
    """The item fails with our own sentence (an ExplainedError), naming the last error's type and none of its words."""
    clock = FakeClock()
    node, job = _job(clock)
    tries = []

    def status(handle):
        tries.append(clock.now)
        raise ProviderUnreachable(f'connection refused for key {KEY}')

    with pytest.raises(ExplainedError) as failed:
        job.run_job(lambda: 'h', status, lambda h: None)

    assert (failed.value.code, str(failed.value)) == (
        'provider_error',
        'the provider could not be reached for 3 minutes (ProviderUnreachable)',
    )
    assert not isinstance(failed.value, MediaJobFailed)
    gaps = [b - a for a, b in zip(tries, tries[1:])]
    assert all(abs(gap - UNREACHABLE_RETRY) < 1e-6 for gap in gaps)
    assert abs((tries[-1] - tries[0]) - UNREACHABLE_LIMIT) < 1e-6
    assert len(tries) == int(UNREACHABLE_LIMIT / UNREACHABLE_RETRY) + 1
    assert any('Cannot reach the provider' in e['message'] for e in _events(node))


def test_a_provider_that_comes_back_within_three_minutes_recovers():
    clock = FakeClock()
    _, job = _job(clock)
    started = {}

    def status(handle):
        started.setdefault('at', clock.now)
        if clock.now - started['at'] < UNREACHABLE_LIMIT - UNREACHABLE_RETRY:
            raise httpx.ConnectError('no route to host')
        return 'done'

    assert job.run_job(lambda: 'h', status, lambda h: 'out') == 'out'


def test_an_unreachable_count_starts_again_once_the_provider_answers():
    clock = FakeClock()
    _, job = _job(clock)
    calls = {'n': 0}

    def status(handle):
        calls['n'] += 1
        # 2.5 minutes down, one answer, 2.5 minutes down again, then done: never 3 minutes in a row
        if calls['n'] <= 11 or 13 <= calls['n'] <= 23:
            raise TimeoutError('read timed out')
        return 'working' if calls['n'] == 12 else 'done'

    assert job.run_job(lambda: 'h', status, lambda h: 'out', poll_interval=1.0) == 'out'


def test_a_failure_that_is_not_about_reaching_the_provider_is_not_retried():
    clock = FakeClock()
    _, job = _job(clock)
    calls = {'n': 0}

    def status(handle):
        calls['n'] += 1
        raise KeyError('status')

    with pytest.raises(KeyError):
        job.run_job(lambda: 'h', status, lambda h: None)
    assert calls['n'] == 1


def test_a_cancel_inside_the_wait_cancels_the_provider_job_and_calls_the_hook():
    flag = {'cancelled': False}
    clock = FakeClock(on_sleep=lambda now: flag.__setitem__('cancelled', now >= 42.0))
    node, job = _job(clock, cancelled=lambda: flag['cancelled'])
    cancelled_jobs = []

    with pytest.raises(MediaCancelled):
        job.run_job(lambda: 'job-7', lambda handle: 'working', lambda h: None, cancel=cancelled_jobs.append)

    assert cancelled_jobs == ['job-7']
    assert len(node.cancel_calls) == 1
    assert 42.0 <= clock.now < 42.0 + 1.0


def test_a_provider_job_submitted_while_a_cancel_landed_is_still_cancelled_at_the_provider():
    # The status worker of an outer block cancels the job while start() submits: the abort registered
    # after that cancel runs at once, so the provider's job is never left running
    clock = FakeClock()
    node, job = _job(clock)
    cancelled_jobs = []

    def start():
        job.cancel()
        return 'job-8'

    with pytest.raises(MediaCancelled):
        job.run_job(start, lambda handle: 'working', lambda h: None, cancel=cancelled_jobs.append)

    assert cancelled_jobs == ['job-8']
    assert len(node.cancel_calls) == 1


def test_a_cancel_while_the_submission_blocks_reaches_the_hook_and_cancels_the_returned_job():
    """No outer block: run_job's own status worker sees the cancel while start() blocks and calls the hook."""
    flag = {'cancelled': False}
    stopped = threading.Event()
    node = make_node(lambda q, job: iter([]), cancelled=lambda: flag['cancelled'], on_cancel=stopped.set)
    clock = FakeClock()
    job = MediaJob(node, 'video', interval=5.0, clock=clock, sleep=clock.sleep)
    cancelled_jobs = []

    def start():
        """The submission: the caller cancels while it is out, and only the node's hook unblocks it."""
        flag['cancelled'] = True
        assert stopped.wait(5.0), 'the cancel hook should have stopped the submission'
        return 'job-9'

    with pytest.raises(MediaCancelled):
        job.run_job(start, lambda handle: 'working', lambda h: None, cancel=cancelled_jobs.append)

    assert cancelled_jobs == ['job-9']
    assert len(node.cancel_calls) == 1


def test_progress_shows_in_the_next_event():
    clock = FakeClock()
    node, job = _job(clock)

    job.progress(12, 30)

    [event] = _events(node)
    assert event['step'] == 12 and event['total'] == 30 and 'step 12 of 30' in event['message']


def test_the_sentence_holds_no_time_so_it_stays_true_while_it_is_shown():
    """Two events of one status minutes apart say the same words; only their elapsed field moves."""
    clock = FakeClock()
    node, job = _job(clock)

    job.status('generating', 'Generating the video')
    clock.sleep(125.0)
    job.status('generating', 'Generating the video')

    first, second = _events(node)
    assert first['message'] == second['message'] == 'Generating the video.'
    assert (first['elapsed'], second['elapsed']) == (0.0, 125.0)


def test_download_progress_is_said_in_bytes_at_the_interval_with_the_note_after_it():
    clock = FakeClock()
    node, job = _job(clock, interval=5.0)

    job.status('downloading', 'Downloading the video model for its first use', note='Later videos start right away.')
    job.progress_bytes(0, 6_938_011_430)
    # Reported after every chunk: an event goes out only once the interval has passed
    for done in range(1, 11):
        clock.sleep(1.0)
        job.progress_bytes(done * 150_000_000, 6_938_011_430)

    messages = [(e.get('bytesDone'), e.get('bytesTotal'), e['message']) for e in _events(node)]
    assert messages == [
        (None, None, 'Downloading the video model for its first use. Later videos start right away.'),
        (
            750_000_000,
            6_938_011_430,
            'Downloading the video model for its first use: 0.8 of 6.9 GB. Later videos start right away.',
        ),
        (
            1_500_000_000,
            6_938_011_430,
            'Downloading the video model for its first use: 1.5 of 6.9 GB. Later videos start right away.',
        ),
    ]
    assert all(e['status'] == 'downloading' for e in _events(node))


def test_a_new_status_starts_with_no_progress_and_no_note():
    """The first event of a status says what is being done and no count, so a line drawn from it holds no stale number."""
    clock = FakeClock()
    node, job = _job(clock)

    job.status('downloading', 'Downloading the video model for its first use', note='Later videos start right away.')
    job.progress_bytes(0, 4_000_000_000)
    clock.sleep(5.0)
    job.tick()
    job.status('loading', 'Loading the video model onto the GPU')
    job.progress(3, 30)

    *_, sized, loading = _events(node)
    assert sized['message'] == 'Downloading the video model for its first use (4.0 GB). Later videos start right away.'
    assert loading['message'] == 'Loading the video model onto the GPU.'
    assert 'bytesDone' not in loading and 'bytesTotal' not in loading and 'step' not in loading
