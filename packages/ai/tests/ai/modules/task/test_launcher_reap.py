# MIT License
# Copyright (c) 2026 Aparavi Software AG

"""A child that exited is not waited on for as long as something else holds its pipes (real processes)."""

import asyncio
import os
import signal
import sys

import pytest

from ai.modules.task.launcher import base, docker as dk, k8s

# The child leaves a grandchild holding both its pipes, writes, and then ends or stays
CHILD = """
import subprocess, sys, time
holder = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
print(holder.pid, flush=True)
sys.stderr.write('refused')
sys.stderr.flush()
time.sleep(float(sys.argv[1]))
"""

# Far below the holder's life, far above the grace
LIMIT = 15


@pytest.fixture(autouse=True)
def short_grace(monkeypatch):
    """Do not wait the whole grace in every test."""
    monkeypatch.setattr(base, 'CONST_PIPE_GRACE', 0.2)


@pytest.fixture
def holders():
    """End the grandchildren a test left behind."""
    pids = []
    yield pids
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


async def _start(holders, stays: float) -> asyncio.subprocess.Process:
    """The child, once its grandchild holds the pipes."""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        '-c',
        CHILD,
        str(stays),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    holders.append(int(await process.stdout.readline()))
    return process


async def test_stopping_a_helper_returns_while_its_stderr_is_held(holders):
    """``_stop`` returns, and what the helper wrote is still there to read."""
    process = await _start(holders, 60)

    async def written():
        while not process.stderr._buffer:
            await asyncio.sleep(0.01)

    # The child writes its stderr after the pid _start read: do not kill it first
    await asyncio.wait_for(written(), LIMIT)
    await asyncio.wait_for(k8s._stop(process), LIMIT)
    assert process.returncode is not None
    assert await asyncio.wait_for(process.stderr.read(), LIMIT) == b'refused'


async def test_the_said_of_an_exited_child_arrives_while_its_pipes_are_held(holders):
    """The docker rollback's read of the attached CLI's stderr ends."""
    process = await _start(holders, 0)
    assert await asyncio.wait_for(base.reap_said(process), LIMIT) == b'refused'


async def test_a_start_refusal_is_read_while_stderr_is_held(holders):
    """A task that ran keeps its stderr for the engine, and its stdout is not closed."""
    process = await _start(holders, 0)
    assert await asyncio.wait_for(dk._start_refusal(process, str), LIMIT) == ''
    assert await asyncio.wait_for(process.stderr.read(), LIMIT) == b'refused'
    assert not process._transport.get_pipe_transport(1).is_closing()
    process._transport.close()


@pytest.mark.parametrize('cli', ['docker', 'kubectl'])
async def test_a_command_that_times_out_returns_while_its_pipes_are_held(holders, monkeypatch, cli):
    """The kill after a timeout does not wait for whoever else holds the command's pipes."""
    real = asyncio.create_subprocess_exec

    async def with_holder(*_argv, **kwargs):
        process = await real(sys.executable, '-c', CHILD, '60', **kwargs)
        holders.append(int(await process.stdout.readline()))
        return process

    monkeypatch.setattr(asyncio, 'create_subprocess_exec', with_holder)
    module, runner = (dk, dk.DockerCli()) if cli == 'docker' else (k8s, k8s.KubectlCli())
    error = module.DockerError if cli == 'docker' else module.K8sError
    with pytest.raises(error, match='timed out'):
        await asyncio.wait_for(runner.run(['version'], timeout=1), LIMIT)


@pytest.mark.parametrize('first', ['reap_said', 'start_refusal'])
async def test_stderr_can_be_read_again_after_a_cancelled_read(holders, monkeypatch, first):
    """A start cancelled while it reads is rolled back, which reads the same stderr again."""
    monkeypatch.setattr(base, 'CONST_PIPE_GRACE', 1)
    process = await _start(holders, 0)
    read = base.reap_said(process) if first == 'reap_said' else dk._start_refusal(process, str)
    reading = asyncio.ensure_future(read)
    await asyncio.sleep(0.3)
    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reading
    assert await asyncio.wait_for(base.reap_said(process), LIMIT) == b'refused'


@pytest.mark.parametrize('stays', [0, 60], ids=['in the grace', 'before the exit'])
async def test_a_cancelled_reap_closes_the_pipes_it_was_given(holders, monkeypatch, stays):
    """The chosen pipe does not stay open behind a cancelled reap, and the other is left alone."""
    monkeypatch.setattr(base, 'CONST_PIPE_GRACE', 30)
    process = await _start(holders, stays)
    reaping = asyncio.ensure_future(base.reap(process, pipes=(2,)))

    async def exited():
        while process.returncode is None:
            await asyncio.sleep(0.01)

    # The engine's Python takes about a second to exit past a child of its own, so wait for the exit
    if not stays:
        await asyncio.wait_for(exited(), LIMIT)
    await asyncio.sleep(0.5)
    assert (process.returncode is None) == bool(stays) and not reaping.done()
    reaping.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reaping
    assert process._transport.get_pipe_transport(2).is_closing()
    assert not process._transport.get_pipe_transport(1).is_closing()
    process._transport.close()


async def test_output_nobody_takes_does_not_hold_the_reap(holders):
    """A pipe paused on a full buffer is closed too, and what had arrived can still be read."""
    loud = CHILD.replace("write('refused')", "write('x' * 40000)")
    # It stays: with a small kernel pipe it blocks in that write, so this test ends it itself
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        '-c',
        loud,
        '60',
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=1024,
    )
    holders.append(int(await process.stdout.readline()))

    async def paused():
        while not process.stderr._paused:
            await asyncio.sleep(0.01)

    await asyncio.wait_for(paused(), LIMIT)
    process.kill()
    await asyncio.wait_for(base.reap(process), LIMIT)
    assert (await asyncio.wait_for(process.stderr.read(), LIMIT)).startswith(b'xxx')


async def test_a_cancelled_drain_of_a_killed_command_closes_its_pipes(holders, monkeypatch):
    """A second cancel, while a killed command's pipes are read, leaves no pipe open on this side."""
    monkeypatch.setattr(base, 'CONST_DRAIN_TIMEOUT', 30)
    process = await _start(holders, 60)
    process.kill()
    draining = asyncio.ensure_future(base.drain_killed(process))
    await asyncio.sleep(0.5)
    assert not draining.done()
    draining.cancel()
    with pytest.raises(asyncio.CancelledError):
        await draining
    assert all(process._transport.get_pipe_transport(fd).is_closing() for fd in (1, 2))
