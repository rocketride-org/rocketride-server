# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Processes, threads and event loops for node code, charged to the request that started them.

Node code reaches all of this as ``self.process`` (``ProcessApi``) and starts
nothing any other way. Every call charges the request current when it is
made; a call made outside any request charges none.

- A child process (``run``, ``popen``) is linked to the request from birth.
  Its CPU, and that of every descendant it waits for, is read while it runs
  and taken from the operating system when it is reaped (``os.wait4``), so
  the request is charged exactly what the child used. The request's tree
  stays open until its last linked child is reaped.
- A thread (``submit``, ``executor``, ``thread``) runs its work in a copy of
  the starting context, so the request stays current inside it, and books
  the CPU the work used on that thread's own clock.
- An event loop (``run_async``) runs on the calling thread, whose request
  step is already measured; its default executor is the metered one.
- A loop of the node's own (``new_event_loop``) may run on a thread of its
  own that never ends (a runner other threads hand coroutines to). Each
  step of each of its tasks is timed on the loop's thread and booked to the
  request current where the task was made: for ``run_coroutine_threadsafe``,
  the submitter's. What a step books is kept off any meter around that
  thread, so it is counted once.
- A pool (``iglobal``, ``engine``) keeps long-lived items (a worker process,
  a client holding one) made with no request; while a request holds an item,
  the item's processes are charged to it.

rocketlib does not import ``ai``: the engine's metrics module registers a
``ProcessMeter`` (``set_meter``) when it loads. Until one is registered,
everything here works and nothing is charged.
"""

import asyncio
import contextvars
import os
import subprocess
import threading
import time
from collections import deque
from collections.abc import Coroutine
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import wait as wait_all
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, Iterator, List, Optional, Protocol, Set

import psutil


# ============================================================================
# CONSTANTS
# ============================================================================

#: Whether the platform reports a reaped child's CPU (Linux, macOS; not Windows)
HAS_WAIT4 = hasattr(os, 'wait4')

#: Seconds a pool item's processes get to end after a terminate before they are killed
CONST_POOL_ITEM_STOP_SECONDS = 5.0

#: Reads of a pool item's process, as a request takes it, before one that is whole is given up on
CONST_BASELINE_READS = 3


# ============================================================================
# METER
# ============================================================================


class ProcessMeter(Protocol):
    """What charges a request: the engine's metrics module implements it."""

    def current_request(self) -> Optional[int]:
        """The request (bare traceId) the current work belongs to, or None."""
        ...

    def add_time_to(self, request: int, timers: Dict[str, float]) -> None:
        """Book milliseconds to a request, from any thread."""
        ...

    def hold(self, request: int) -> None:
        """Keep a request's tree open until ``release``."""
        ...

    def release(self, request: int) -> None:
        """Drop one hold; the tree closes with its last hold once its close was asked for."""
        ...

    def detach(self) -> Any:
        """Make no request current on this thread; returns what ``restore`` puts back."""
        ...

    def restore(self, previous: Any, excluded_ms: float) -> None:
        """Put back what ``detach`` returned, and keep ``excluded_ms`` of this thread's CPU off its request."""
        ...

    def take_excluded(self) -> float:
        """The engine work (ms) this thread recorded since the last call, then zero."""
        ...

    def exclude(self, ms: float) -> None:
        """Keep ``ms`` of this thread's CPU off whatever measures the thread: it is booked elsewhere."""
        ...


class _NoMeter:
    """The meter before the engine registers one: no request, nothing booked."""

    def current_request(self) -> Optional[int]:
        return None

    def add_time_to(self, request: int, timers: Dict[str, float]) -> None:
        pass

    def hold(self, request: int) -> None:
        pass

    def release(self, request: int) -> None:
        pass

    def detach(self) -> Any:
        return None

    def restore(self, previous: Any, excluded_ms: float) -> None:
        pass

    def take_excluded(self) -> float:
        return 0.0

    def exclude(self, ms: float) -> None:
        pass


_meter: ProcessMeter = _NoMeter()


def set_meter(meter: Optional[ProcessMeter]) -> None:
    """
    Register what charges requests (the engine's metrics module does, when it loads).

    Args:
        meter: The meter, or None to charge nothing.
    """
    global _meter
    _meter = meter if meter is not None else _NoMeter()


@contextmanager
def engine_work() -> Iterator[None]:
    """
    Run work that belongs to the engine, not to the request that happened to trigger it.

    A node global is built and ended inside whichever request first or last
    touches it, but it serves every control that shares it. Inside this
    block no request is current, so what it starts (threads, processes) is
    charged to no request, and the CPU it used on this thread is kept off
    the triggering request's stopwatch. That CPU stays in the engine's
    total: the owner's on a private engine, part of the rest a shared engine
    splits by share.
    """
    previous = _meter.detach()
    started = time.thread_time()
    try:
        yield
    finally:
        _meter.restore(previous, (time.thread_time() - started) * 1000.0)


# ============================================================================
# CPU OF A PROCESS
# ============================================================================


def subtree_cpu_ms(pid: int, whole: bool = False) -> Optional[float]:
    """
    The CPU a live process and its live descendants have used, including the descendants they reaped.

    Args:
        pid: The process.
        whole: True to refuse a read that leaves out a descendant's CPU: one
            that ended mid-read may have been reaped by a process already
            read, and one that cannot be read reaches its parent's counters
            once reaped; either way its CPU would be left out of this read
            and counted in full in a later one.

    Returns:
        Milliseconds, or None when the process is gone or cannot be read,
        its own CPU included (with ``whole``, also when a descendant ended
        mid-read or cannot be read).
    """
    # Step 1: the process and every live descendant
    try:
        root = psutil.Process(pid)
        processes = [root] + root.children(recursive=True)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return None

    # Step 2: each one's running total, with the descendants it has reaped;
    # without the process's own, what is left is no figure for it at all
    total = 0.0
    for process in processes:
        try:
            times = process.cpu_times()
        except psutil.NoSuchProcess:
            if whole or process is root:
                return None
            continue
        except psutil.AccessDenied:
            # A descendant read now cannot keep its CPU out of a whole read: it
            # reaches its parent's reaped counters once the parent waits for it
            if whole or process is root:
                return None
            continue
        total += (
            times.user + times.system + getattr(times, 'children_user', 0.0) + getattr(times, 'children_system', 0.0)
        )
    return total * 1000.0


def _process_state(pid: int) -> tuple:
    """
    A process's start time (what ties it to its pid) and whether it is still running.

    Returns:
        ``(start, running)``: ``start`` is None when the process is gone;
        ``running`` is False for a zombie waiting to be reaped.
    """
    try:
        process = psutil.Process(pid)
        return process.create_time(), process.status() != psutil.STATUS_ZOMBIE
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return None, False


# ============================================================================
# CHILD PROCESSES
# ============================================================================


@dataclass
class _Child:
    """A child process linked to a request."""

    request: int  # The request it is charged to
    charged_ms: float  # Its running CPU total already charged (its total when linked, for a pool item)
    started: Optional[float] = None  # Its start time when linked: a pid reused by another process has another


def _is_linked_process(child: _Child, started: Optional[float]) -> bool:
    """Whether a process's start time (None: gone) is the linked process's: a pid reused by another has another."""
    return started is not None and (child.started is None or abs(started - child.started) <= 0.01)


class ChildTable:
    """The child processes charged to a request, by pid (one per node engine: ``CHILDREN``)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_pid: Dict[int, _Child] = {}
        # Pids inside os.wait4 (and how many waits): whatever entry the pid
        # has, a pool item's next holder included, is left to the reap
        self._reaping: Dict[int, int] = {}

    def link(self, pid: int, request: Optional[int], baseline: float = 0.0) -> Optional[_Child]:
        """
        Charge a process to a request from now on; the request stays open until it is unlinked or reaped.

        Args:
            pid: The process.
            request: The request, or None to charge nothing.
            baseline: The process's running CPU total already used before the link.

        Returns:
            The entry made for it, which its ``unlink`` or ``reaped`` names;
            None when nothing is charged.
        """
        if request is None:
            return None
        started, _ = _process_state(pid)
        child = _Child(request, baseline, started)
        # Held before the entry is seen: a sample that finds the process gone
        # at once releases a hold that exists
        _meter.hold(request)
        with self._lock:
            replaced = self._by_pid.get(pid)
            self._by_pid[pid] = child
        # An entry for a process that ended unseen, whose pid this one now has
        if replaced is not None:
            _meter.release(replaced.request)
        return child

    def _pop(self, pid: int, child: Optional[_Child]) -> bool:
        """
        Remove a process's entry, only if it is still the one named (caller holds the lock).

        Its pid is free once the process is reaped: a child started in the
        meantime may have it, linked to another request, and that entry is
        left alone.

        Args:
            pid: The process.
            child: The entry ``link`` made for it, or None.

        Returns:
            True when the entry was removed.
        """
        if child is None or self._by_pid.get(pid) is not child:
            return False
        del self._by_pid[pid]
        return True

    def unlink(self, pid: int, child: Optional[_Child]) -> bool:
        """
        Stop charging a process (a pool item given back): book what it used since the last read.

        Args:
            pid: The process.
            child: The entry ``link`` made for it.

        Returns:
            False when the entry is left to a reap under way (``mark_reaping``),
            which books the rest and releases the request; True otherwise.
        """
        with self._lock:
            if child is None or self._by_pid.get(pid) is not child:
                return True
        # Step 1: the last read, taken before the entry: a reap meanwhile still finds it.
        # It counts only if the pid still names the linked process after it
        total = subtree_cpu_ms(pid)
        linked = _is_linked_process(child, _process_state(pid)[0])

        # Step 2: book and release, unless its reap settled it meanwhile, or the
        # process is gone into a reap under way (which books the rest)
        with self._lock:
            if self._by_pid.get(pid) is not child:
                return True
            if not linked and pid in self._reaping:
                return False
            del self._by_pid[pid]
            delta = total - child.charged_ms if linked and total is not None else 0.0
            if delta > 0:
                _meter.add_time_to(child.request, {'cpu_child': delta})
        _meter.release(child.request)
        return True

    def reaped(self, pid: int, lifetime_ms: float, child: Optional[_Child]) -> None:
        """
        A linked process was reaped: book the rest of its lifetime CPU and release its request.

        Args:
            pid: The process.
            lifetime_ms: Its whole CPU, with the descendants it waited for (``os.wait4``).
            child: The entry ``link`` made for it.
        """
        with self._lock:
            if not self._pop(pid, child):
                return
        if lifetime_ms > child.charged_ms:
            _meter.add_time_to(child.request, {'cpu_child': lifetime_ms - child.charged_ms})
        _meter.release(child.request)

    def mark_reaping(self, pid: int, reaping: bool) -> None:
        """
        Mark a process as inside ``os.wait4``, or no longer.

        Once ``os.wait4`` returns, the process is gone until ``reaped`` books
        what the reap reported; a sample in that gap would release the request
        without it. A sample leaves the pid's entry to its reap, whichever
        entry it is: a pool item handed to the next request during a blocking
        wait has a new one.

        Args:
            pid: The process.
            reaping: True as the wait starts; False once the reap is booked, or
                when the wait reaped nothing.
        """
        with self._lock:
            waits = self._reaping.get(pid, 0) + (1 if reaping else -1)
            if waits > 0:
                self._reaping[pid] = waits
            else:
                self._reaping.pop(pid, None)

    def sample(self) -> None:
        """
        Book what each linked process used since the last read; release one that ended unseen.

        Called before each periodic snapshot. A process that exited and was
        reaped by someone else, or sits unreaped, is unlinked here so its
        request can close. A pid that now names another process (the kernel
        reused it) is released without reading it. A process inside its reap
        (``mark_reaping``) is left to the reap.
        """
        # Step 0: the children dropped before they were reaped: reaped here, their CPU booked
        for _ in range(len(_DROPPED)):
            dropped = _DROPPED.popleft()
            if dropped.poll() is None:
                _DROPPED.append(dropped)

        with self._lock:
            linked = list(self._by_pid.items())
        for pid, child in linked:
            # Step 1: still the process that was linked?
            started, running = _process_state(pid)
            if not _is_linked_process(child, started):
                with self._lock:
                    # Gone because it is being reaped: the reap books the rest
                    gone = self._by_pid.get(pid) is child and pid not in self._reaping
                    if gone:
                        del self._by_pid[pid]
                if gone:
                    _meter.release(child.request)
                continue

            # Step 2: what it used since the last read, booked under the lock:
            # a reap or unlink on another thread cannot release the request
            # (and its snapshot deliver the tree) before the charge is on it
            total = subtree_cpu_ms(pid)
            if total is not None:
                # A read of the linked process only: reaped mid-read, its pid may
                # already name another (the reap, or the next sample, settles it)
                if not _is_linked_process(child, _process_state(pid)[0]):
                    continue
                with self._lock:
                    current = self._by_pid.get(pid) is child
                    delta = total - child.charged_ms if current else 0.0
                    if delta > 0:
                        child.charged_ms = total
                        _meter.add_time_to(child.request, {'cpu_child': delta})

            # Step 3: a zombie's total is final: release its request (unless its reap is under way)
            if not running:
                # Only the entry read above: the pid may have been linked anew since
                with self._lock:
                    final = self._by_pid.get(pid) is child and pid not in self._reaping
                    if final:
                        del self._by_pid[pid]
                if final:
                    _meter.release(child.request)


CHILDREN = ChildTable()

#: Set while a pool item is being made: the processes started then are part of the item
_CAPTURE: contextvars.ContextVar[Optional[List['MeteredPopen']]] = contextvars.ContextVar(
    'rr_process_capture', default=None
)

#: Linked children dropped before they were reaped: the next ``CHILDREN.sample`` reaps them
_DROPPED: Deque['MeteredPopen'] = deque()


class MeteredPopen(subprocess.Popen):
    """
    ``subprocess.Popen`` whose child is charged to the request that started it.

    The child is linked to the current request at birth. Where the platform
    reports it (``os.wait4``), the reap returns the child's whole CPU, with
    the descendants it waited for; elsewhere the reap releases the request
    with what the last read saw. A process started while a pool item is
    being made belongs to the item instead, and is charged to whichever
    request holds the item.
    """

    #: The entry ``CHILDREN.link`` made for the child; None while it is charged to no request
    _rr_child: Optional[_Child] = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Start the child exactly as ``subprocess.Popen`` does, then link it."""
        super().__init__(*args, **kwargs)
        captured = _CAPTURE.get()
        if captured is not None:
            captured.append(self)
        else:
            self._rr_child = CHILDREN.link(self.pid, _meter.current_request())

    def __del__(self, _dropped: Deque['MeteredPopen'] = _DROPPED) -> None:
        """
        ``Popen.__del__``, except for a linked child still unreaped: the next sample reaps it.

        The original reaps such a child later (``subprocess._cleanup``) with
        ``os.waitpid``, which reports no CPU. A finalizer runs inside garbage
        collection, where taking a lock could deadlock, so it only queues the
        child; the queue keeps it alive until it is reaped.
        """
        if self._rr_child is not None and self.returncode is None:
            _dropped.append(self)
            return
        super().__del__()

    def _wait4(self, wait_flags: int) -> tuple:
        """
        ``os.wait4`` on the child, booking a reap's CPU; the child table leaves the child to it meanwhile.

        Args:
            wait_flags: ``os.wait4``'s options (0, or ``os.WNOHANG``).

        Returns:
            ``(pid, status)`` as ``os.waitpid`` returns them.

        Raises:
            ChildProcessError: The child was reaped elsewhere (its request is
                released with nothing more booked).
        """
        CHILDREN.mark_reaping(self.pid, True)
        try:
            try:
                pid, sts, usage = os.wait4(self.pid, wait_flags)
            except ChildProcessError:
                CHILDREN.reaped(self.pid, 0.0, self._rr_child)
                raise
            # The entry read now: a pool item handed on during a blocking wait has its next holder's
            if pid == self.pid:
                CHILDREN.reaped(self.pid, (usage.ru_utime + usage.ru_stime) * 1000.0, self._rr_child)
            return pid, sts
        finally:
            # Booked, or still running (WNOHANG): a sample may read, or release, it again
            CHILDREN.mark_reaping(self.pid, False)

    def _try_wait(self, wait_flags: int):
        """The reap inside ``Popen.wait`` (subprocess 3.12 and 3.14), through ``os.wait4`` where it exists."""
        if not HAS_WAIT4:
            return super()._try_wait(wait_flags)
        try:
            return self._wait4(wait_flags)
        except ChildProcessError:
            # The original's own handling: the child is gone and its status unknown
            return self.pid, 0

    def poll(self) -> Optional[int]:
        """``Popen.poll``, reaping through ``os.wait4`` where it exists."""
        if self.returncode is not None:
            return self.returncode
        if not HAS_WAIT4:
            returncode = super().poll()
            if returncode is not None:
                CHILDREN.unlink(self.pid, self._rr_child)
            return returncode
        # The reap holds the Popen's own lock, as the original's does: a thread
        # inside wait() holds it, and that wait books the exit
        if not self._waitpid_lock.acquire(False):
            return None
        try:
            if self.returncode is not None:
                return self.returncode
            try:
                pid, sts = self._wait4(os.WNOHANG)
            except ChildProcessError:
                # Reaped outside this object: status unknown, as the original reports it
                self.returncode = 0
                return self.returncode
            if pid == self.pid:
                self.returncode = os.waitstatus_to_exitcode(sts)
            return self.returncode
        finally:
            self._waitpid_lock.release()

    def wait(self, timeout: Optional[float] = None) -> int:
        """``Popen.wait``; without ``os.wait4`` the reap releases the request with what the last read saw."""
        returncode = super().wait(timeout)
        if not HAS_WAIT4:
            CHILDREN.unlink(self.pid, self._rr_child)
        return returncode


# ============================================================================
# THREADS
# ============================================================================


def _metered(fn: Callable[..., Any], request: Optional[int], context: contextvars.Context) -> Callable[..., Any]:
    """
    Wrap ``fn`` to run in ``context`` and book the CPU it used on its thread to ``request``.

    Args:
        fn: The work.
        request: The request to charge, or None.
        context: The context it runs in (a copy of the starter's).

    Returns:
        The wrapped work.
    """

    def run(*args: Any, **kwargs: Any) -> Any:
        # Engine work an earlier item left on this pool thread is not this item's
        _meter.take_excluded()
        started = time.thread_time()
        try:
            return context.run(fn, *args, **kwargs)
        finally:
            # A node global built on this thread (engine work) is not the request's
            used = (time.thread_time() - started) * 1000.0 - _meter.take_excluded()
            if request is not None and used > 0:
                _meter.add_time_to(request, {'cpu_thread': used})

    return run


class MeteredExecutor(ThreadPoolExecutor):
    """A thread pool whose every item runs in its submitter's context and is charged to its request."""

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future:
        """Submit work charged to the current request."""
        return super().submit(_metered(fn, _meter.current_request(), contextvars.copy_context()), *args, **kwargs)

    def submit_detached(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future:
        """Submit work that belongs to no request: nothing it does is charged to one."""
        context = contextvars.Context()
        return super().submit(_metered(fn, None, context), *args, **kwargs)


class _SharedExecutor(ThreadPoolExecutor):
    """
    The metered executor as an event loop's default: the loop's shutdown leaves the shared pool running.

    A ``ThreadPoolExecutor`` because ``set_default_executor`` accepts nothing
    else; it never starts a thread of its own, since every submit goes to
    the shared pool. Its shutdown waits for the work its own loop submitted,
    as ``asyncio.run`` expects of a loop's default executor; other loops'
    work keeps running.
    """

    def __init__(self) -> None:
        super().__init__()
        self._jobs_lock = threading.Lock()
        self._jobs: Set[Future] = set()  # This loop's work not yet done

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future:
        job = METERED_EXECUTOR.submit(fn, *args, **kwargs)
        with self._jobs_lock:
            self._jobs.add(job)
        job.add_done_callback(self._job_done)
        return job

    def _job_done(self, job: Future) -> None:
        with self._jobs_lock:
            self._jobs.discard(job)

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        with self._jobs_lock:
            jobs = list(self._jobs)
        if cancel_futures:
            for job in jobs:
                job.cancel()
        if wait:
            wait_all(jobs)


#: The node engine's one metered thread pool
METERED_EXECUTOR = MeteredExecutor(thread_name_prefix='rr-process')


class _MeteredCoroutine(Coroutine):
    """
    A task's coroutine, each step of which is booked to the request the task was made in.

    The task drives it as it drives the coroutine inside: ``send``, ``throw``
    and ``close`` pass straight through, and every other attribute is the
    coroutine's own (its frame and name, for the task's repr and stack), so
    the task's results, exceptions, cancellation and context are unchanged.
    """

    __slots__ = ('_coro', '_request')

    def __init__(self, coro: Coroutine, request: int) -> None:
        """
        Args:
            coro: The task's coroutine.
            request: The request its steps are booked to.
        """
        self._coro = coro
        self._request = request

    def send(self, value: Any) -> Any:
        return self._step(self._coro.send, value)

    def throw(self, typ: Any, val: Any = None, tb: Any = None) -> Any:
        if val is None and tb is None:
            return self._step(self._coro.throw, typ)
        return self._step(self._coro.throw, typ, val, tb)

    def close(self) -> None:
        self._coro.close()

    def __await__(self) -> Any:
        return self._coro.__await__()

    def __getattr__(self, name: str) -> Any:
        if name in _MeteredCoroutine.__slots__:
            raise AttributeError(name)
        return getattr(self._coro, name)

    def _step(self, resume: Callable[..., Any], *args: Any) -> Any:
        """
        Run one step of the coroutine and book the CPU it used on this thread.

        Engine work inside the step (a node global built there) comes off what
        is booked. The whole step is then recorded as excluded on this thread,
        so a meter around it (the loop thread's ``_metered``, a request step's
        stopwatch) does not count it again.
        """
        # What was recorded on this thread before the step is put back with it
        before = _meter.take_excluded()
        started = time.thread_time()
        try:
            return resume(*args)
        finally:
            step_ms = (time.thread_time() - started) * 1000.0
            used = step_ms - _meter.take_excluded()
            if used > 0:
                _meter.add_time_to(self._request, {'cpu_thread': used})
            _meter.exclude(before + step_ms)


def _metered_task(loop: asyncio.AbstractEventLoop, coro: Coroutine, **kwargs: Any) -> asyncio.Task:
    """
    The task factory of a loop made by ``new_event_loop``: each task's steps are booked to its request.

    The request is the one current in the context the task runs in, as it is
    made: for ``run_coroutine_threadsafe`` that is a copy of the submitter's
    context, so the submitter's request. A task made with no request current
    is a plain task, and books nothing.

    Args:
        loop: The loop.
        coro: The task's coroutine.
        **kwargs: What ``create_task`` passes on (``context``; from 3.13 also ``name``, ``eager_start``).

    Returns:
        The task.
    """
    context = kwargs.get('context')
    # Read from a copy: the task may be made from inside its own context, which cannot be entered twice
    request = context.copy().run(_meter.current_request) if context is not None else _meter.current_request()
    if request is not None:
        coro = _MeteredCoroutine(coro, request)
    return asyncio.Task(coro, loop=loop, **kwargs)


def new_event_loop() -> asyncio.AbstractEventLoop:
    """
    ``asyncio.new_event_loop``, with each task's steps charged to its request and the metered thread pool as the loop's default executor.

    A loop like this often runs on a thread of its own that never ends (a
    runner other threads hand coroutines to with
    ``run_coroutine_threadsafe``), where nothing measures the work per
    request. So its task factory times each step of each task on the loop's
    thread and books it as ``cpu_thread`` to the request current where the
    task was made (the submitter's, for ``run_coroutine_threadsafe``); a task
    made with no request books nothing. What a step books is kept off any
    meter around the loop's thread.

    ``run_in_executor(None, ...)`` and ``asyncio.to_thread`` on the loop go to
    the metered pool, charged to the request of the coroutine that called
    them; closing the loop leaves the shared pool running. It backs
    ``ProcessApi.new_event_loop``. The engine's own server loop
    (``ai.node.server_loop``) keeps asyncio's executor: data_conn's request
    steps run on it, and they must not share the node pool.
    """
    loop = asyncio.new_event_loop()
    loop.set_default_executor(_SharedExecutor())
    loop.set_task_factory(_metered_task)
    return loop


class MeteredThread(threading.Thread):
    """A thread whose target runs in its starter's context and is charged to its request."""

    def __init__(self, target: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        super().__init__(
            *args,
            target=_metered(target, _meter.current_request(), contextvars.copy_context()),
            **kwargs,
        )


# ============================================================================
# POOLS
# ============================================================================


@dataclass
class _Item:
    """One pool item: what ``create()`` returned, the processes it started, and the request holding it."""

    value: Any
    procs: List[MeteredPopen] = field(default_factory=list)
    request: Optional[int] = None


class HeldItems:
    """Pool items out, by the request that took them (one per node engine: ``HELD``)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_request: Dict[int, List[tuple]] = {}

    def add(self, request: int, pool: 'ProcessPool', item: _Item) -> None:
        with self._lock:
            self._by_request.setdefault(request, []).append((pool, item))

    def remove(self, request: int, pool: 'ProcessPool', item: _Item) -> None:
        with self._lock:
            held = self._by_request.get(request, [])
            self._by_request[request] = [(p, i) for p, i in held if i is not item]
            if not self._by_request[request]:
                del self._by_request[request]

    def request_ended(self, request: int) -> None:
        """
        The request's pipe was released: put back every item it still holds, naming each pool.

        Args:
            request: The request (bare traceId).
        """
        with self._lock:
            held = self._by_request.pop(request, [])
        for pool, item in held:
            # Imported here: rocketlib's logging needs the engine
            from .engine import warning

            # Each item on its own: a node thread may be putting the same item
            # back at this moment (and another request taking it next), and
            # the request's close must still happen
            try:
                if pool.put_held(item, request):
                    warning(f'Pool "{pool.name}": an item was still out when its request ended; put back')
            except Exception as e:
                warning(f'Pool "{pool.name}": putting back an item of an ended request failed: {e}')


HELD = HeldItems()


def _close_procs(procs: List[MeteredPopen]) -> None:
    """End the processes a pool item's ``create()`` started: terminate each, and kill one still running after the grace period."""
    for proc in procs:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=CONST_POOL_ITEM_STOP_SECONDS)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def _close_item(item: _Item) -> None:
    """Close a pool item: its own ``close()`` if it has one, then end the processes it started."""
    close = getattr(item.value, 'close', None)
    if callable(close):
        try:
            close()
        except Exception:
            pass
    _close_procs(item.procs)


def _baseline_ms(pid: int) -> Optional[float]:
    """
    A pool item's process total as a request takes it, from a whole read.

    A read that lost a descendant reaped mid-read would leave that CPU out
    of the baseline and in the next read, charging the request for work done
    before it took the item: such a read is taken again.

    Args:
        pid: The process.

    Returns:
        Milliseconds, or None when no read was whole (the process is gone).
    """
    for _ in range(CONST_BASELINE_READS):
        total = subtree_cpu_ms(pid, whole=True)
        if total is not None:
            return total
    return None


class ProcessPool:
    """Items made by ``create()`` when needed, at most ``max_items``, each held by one request at a time."""

    def __init__(
        self, name: str, create: Callable[[], Any], max_items: int, validate: Optional[Callable[[Any], bool]]
    ) -> None:
        self.name = name
        self.max_items = max_items
        self._create = create
        self._validate = validate
        self._cond = threading.Condition()
        self._idle: List[_Item] = []
        self._out: Dict[int, _Item] = {}  # id(value) -> item, for the items taken and not put back
        # id(value) -> item, for the items put back or retired and not yet kept or closed
        self._returning: Dict[int, _Item] = {}
        self._count = 0  # items idle + out
        self._closed = False

    def get(self, timeout: Optional[float] = None, *, out_elsewhere: Optional[Callable[[Any], bool]] = None) -> Any:
        """
        Take an item; its processes are charged to the current request until ``put``.

        Args:
            timeout: Seconds to wait for a free item; None waits as long as it takes.
            out_elsewhere: Whether an object is still out of another pool of this
                name (one its scope closed with items out).

        Returns:
            The item.

        Raises:
            TimeoutError: No item was free in time.
            RuntimeError: The pool is closed, or closed while the item was made.
            ValueError: ``create()`` returned an object that is already out.
        """
        item = self._take(timeout)
        with self._cond:
            # put finds an item by its object: an object already out, idle,
            # or still being given back (and maybe closed) cannot be a second item
            duplicate = (
                id(item.value) in self._out
                or id(item.value) in self._returning
                or any(idle.value is item.value for idle in self._idle)
                or (out_elsewhere is not None and out_elsewhere(item.value))
            )
            # A pool closed while the item was made or taken hands nothing more out
            refused = duplicate or self._closed
            if refused:
                self._count -= 1
                self._cond.notify()
            else:
                self._out[id(item.value)] = item
        if duplicate:
            # Only the processes this create() started: the object is the other item's
            _close_procs(item.procs)
            raise ValueError(f'Pool "{self.name}": create() returned an object already out; each item must be its own')
        if refused:
            _close_item(item)
            raise RuntimeError(f'Pool "{self.name}" is closed')
        item.request = _meter.current_request()
        if item.request is not None:
            for proc in item.procs:
                baseline = _baseline_ms(proc.pid)
                # A process with no whole read is not linked: it has ended, and what it used is not this request's
                proc._rr_child = None if baseline is None else CHILDREN.link(proc.pid, item.request, baseline)
            HELD.add(item.request, self, item)
        return item.value

    def put(self, value: Any, *, discard: bool = False) -> None:
        """Give an item back; ``discard`` closes it instead of keeping it."""
        with self._cond:
            item = self._out.pop(id(value), None)
            if item is not None:
                self._returning[id(value)] = item
        if item is None:
            raise ValueError(f'Pool "{self.name}": that item is not out of this pool')
        self._return(item, discard)

    def put_held(self, item: _Item, request: int) -> bool:
        """
        Give back an item that a request still held when it ended.

        Args:
            item: The item, as the request took it.
            request: The request that ended.

        Returns:
            False when the request had already given it back: the item may
            be out to another request by now, and stays with it.
        """
        with self._cond:
            if self._out.get(id(item.value)) is not item or item.request != request:
                return False
            del self._out[id(item.value)]
            self._returning[id(item.value)] = item
        self._return(item, False)
        return True

    def is_out(self, value: Any) -> bool:
        """Whether ``value`` is an item taken from this pool and not yet given back."""
        with self._cond:
            return id(value) in self._out

    def is_held(self, value: Any) -> bool:
        """Whether ``value`` is an item taken from this pool, or given back and not yet kept or closed."""
        with self._cond:
            return id(value) in self._out or id(value) in self._returning

    def _return(self, item: _Item, discard: bool) -> None:
        """Stop charging an item to the request that took it, then keep or close it."""
        kept = False
        try:
            if item.request is not None:
                for proc in item.procs:
                    # An entry left to a reap under way keeps its name: that reap settles it
                    if CHILDREN.unlink(proc.pid, proc._rr_child):
                        proc._rr_child = None
                HELD.remove(item.request, self, item)
                item.request = None
            kept = self._give_back(item, discard)
        finally:
            # Closed (or lost to an error): the object is free again. A kept
            # item was released as it went idle, and may be out again by now
            if not kept:
                with self._cond:
                    self._returning.pop(id(item.value), None)

    def _take(self, timeout: Optional[float]) -> _Item:
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._cond:
            while True:
                if self._closed:
                    raise RuntimeError(f'Pool "{self.name}" is closed')
                if self._idle:
                    return self._idle.pop()
                if self._count < self.max_items:
                    # Reserve the slot; the item is made outside the lock
                    self._count += 1
                    break
                remaining = None if deadline is None else deadline - time.monotonic()
                if (remaining is not None and remaining <= 0) or not self._cond.wait(remaining):
                    raise TimeoutError(f'Pool "{self.name}": no item free within {timeout} s')
        try:
            return self._make()
        except BaseException:
            with self._cond:
                self._count -= 1
                self._cond.notify()
            raise

    def _make(self) -> _Item:
        """
        Make an item with no request: its start-up is not charged to whichever request needed it first.

        It is made on a thread of its own, not on the metered pool: a caller
        that is itself a worker of that pool must never wait for a free one.
        """
        made: Future = Future()

        def make() -> None:
            procs: List[MeteredPopen] = []
            token = _CAPTURE.set(procs)
            try:
                made.set_result(_Item(self._create(), procs))
            except BaseException as e:
                # A create() that failed after starting processes: nothing
                # else holds them, so they are ended before its slot is freed
                try:
                    _close_procs(procs)
                except Exception:
                    pass
                made.set_exception(e)
            finally:
                _CAPTURE.reset(token)

        # An empty context: no request is current while the item is made
        maker = threading.Thread(
            target=contextvars.Context().run, args=(make,), name=f'rr-pool-{self.name}', daemon=True
        )
        maker.start()
        # The caller waits for the item, which burns no CPU
        return made.result()

    def _give_back(self, item: _Item, discard: bool) -> bool:
        """
        Keep a given-back item idle, or close it.

        Args:
            item: The item.
            discard: True to close it whatever its health.

        Returns:
            True when it was kept.
        """
        healthy = not discard and all(proc.poll() is None for proc in item.procs)
        if healthy and self._validate is not None:
            try:
                healthy = bool(self._validate(item.value))
            except Exception:
                healthy = False
        with self._cond:
            keep = healthy and not self._closed
            if keep:
                # Idle, it is the pool's again: the next get may take it at once
                self._idle.append(item)
                self._returning.pop(id(item.value), None)
            else:
                # The next request that needs one makes a new one
                self._count -= 1
            self._cond.notify()
        if not keep:
            # A give-back often runs in a node's close: a failing item is logged, never raised there
            try:
                _close_item(item)
            except Exception as e:
                from .engine import warning

                warning(f'Pool "{self.name}": closing an item failed: {e}')
        return keep

    def close(self, abandon: bool = False) -> None:
        """
        Close the idle items now; the items out close when they are put back.

        Args:
            abandon: Also close the items taken with no request and still out
                (see ``retire``).
        """
        self.close_idle(self.retire(abandon))

    def retire(self, abandon: bool = False) -> List[_Item]:
        """
        Hand nothing more out: a checkout still being made is refused as it ends.

        The items returned stay reserved (``is_held``) until ``close_idle`` has
        closed them: a pool of the same name cannot hand one out meanwhile.

        Args:
            abandon: Also take the items taken with no request and still out:
                after a ``beginGlobal`` that failed, nothing will give them back.
                An item a request holds still closes when it is put back.

        Returns:
            The items to close, for ``close_idle``.
        """
        with self._cond:
            self._closed = True
            items, self._idle = self._idle, []
            if abandon:
                for item in [item for item in self._out.values() if item.request is None]:
                    del self._out[id(item.value)]
                    items.append(item)
            for item in items:
                self._returning[id(item.value)] = item
            self._cond.notify_all()
        return items

    def close_idle(self, idle: List[_Item]) -> None:
        """
        Close the items ``retire`` returned, then release them.

        Args:
            idle: The items.
        """
        for item in idle:
            # Each item on its own: one that fails to close must not leave the rest running
            try:
                _close_item(item)
            except Exception as e:
                from .engine import warning

                warning(f'Pool "{self.name}": closing an item failed: {e}')
            finally:
                with self._cond:
                    self._returning.pop(id(item.value), None)


class PoolScope:
    """Named pools: one scope per node global (``iglobal``) and one per node engine (``engine``)."""

    def __init__(self, shared: bool) -> None:
        """
        Args:
            shared: True for the node engine's scope, which every node global defines into.
        """
        self._shared = shared
        self._pools: Dict[str, ProcessPool] = {}
        self._closed: List[ProcessPool] = []  # Pools closed with items out: those still come back through put
        self._lock = threading.Lock()

    def define_pool(
        self,
        name: str,
        create: Callable[[], Any],
        max_items: int,
        *,
        validate: Optional[Callable[[Any], bool]] = None,
    ) -> None:
        """
        Define a named pool (in ``beginGlobal``).

        Args:
            name: The pool's name in this scope.
            create: Makes one item; the processes it starts belong to the item.
            max_items: The most items at once.
            validate: Checks an item as it is given back; False closes it.

        Raises:
            ValueError: The name is already defined on this node global, or an
                engine pool of this name has another ``max_items``.
        """
        with self._lock:
            pool = self._pools.get(name)
            if pool is None:
                self._pools[name] = ProcessPool(name, create, max_items, validate)
            elif not self._shared:
                raise ValueError(f'Pool "{name}" is already defined on this node global')
            elif pool.max_items != max_items:
                raise ValueError(f'Engine pool "{name}" is defined with max_items={pool.max_items}')

    def get(self, name: str, timeout: Optional[float] = None) -> Any:
        """Take an item of the named pool; its processes are charged to the current request until ``put``."""
        with self._lock:
            pool = self._pools[name]
            retired = [p for p in self._closed if p.name == name]
        # An object still out of a closed pool of this name, or still being given
        # back to it (and closed), cannot be a new item: put could not tell the
        # two leases apart
        out_elsewhere = (lambda value: any(p.is_held(value) for p in retired)) if retired else None
        return pool.get(timeout, out_elsewhere=out_elsewhere)

    def put(self, name: str, item: Any, *, discard: bool = False) -> None:
        """Give an item back to the named pool, or to the pool of that name closed while it was out; ``discard`` closes it instead."""
        with self._lock:
            pool = self._pools.get(name)
            if pool is None or not pool.is_out(item):
                pool = next((p for p in self._closed if p.name == name and p.is_out(item)), pool)
        if pool is None:
            raise KeyError(name)
        pool.put(item, discard=discard)

    @contextmanager
    def pool(self, name: str, timeout: Optional[float] = None) -> Iterator[Any]:
        """``with scope.pool(name) as item:`` takes an item now and gives it back when the block ends."""
        item = self.get(name, timeout)
        try:
            yield item
        finally:
            self.put(name, item)

    def close(self, abandon: bool = False) -> None:
        """
        Close every pool of the scope: nothing more is taken, and the items out close as they come back.

        Args:
            abandon: Also close the items taken with no request and still out
                (``ProcessPool.retire``): a ``beginGlobal`` that failed. The
                pools an earlier close already closed are included: a
                ``beginGlobal`` that ended its global itself (its
                ``endGlobal`` closed the pools, without abandon) and then
                raised left out the items it took.
        """
        with self._lock:
            pools, self._pools = list(self._pools.values()), {}
            earlier = list(self._closed) if abandon else []
            self._closed.extend(pools)
            # Every pool stops handing out items before any item's teardown,
            # which may take a while: nothing is taken once the close has begun
            closing = pools + earlier
            idle = [pool.retire(abandon) for pool in closing]
        for pool, items in zip(closing, idle):
            pool.close_idle(items)


#: The node engine's pools, shared by every node global
ENGINE_POOLS = PoolScope(shared=True)


# ============================================================================
# THE NODE API
# ============================================================================


class _NodePools:
    """The node engine's pools as one node type sees them: its pool names are its own."""

    def __init__(self, scope: PoolScope, namespace: str) -> None:
        self._scope = scope
        self._namespace = namespace

    def _key(self, name: str) -> str:
        return f'{self._namespace}:{name}' if self._namespace else name

    def define_pool(
        self,
        name: str,
        create: Callable[[], Any],
        max_items: int,
        *,
        validate: Optional[Callable[[Any], bool]] = None,
    ) -> None:
        """``PoolScope.define_pool`` under this node type's name."""
        self._scope.define_pool(self._key(name), create, max_items, validate=validate)

    def get(self, name: str, timeout: Optional[float] = None) -> Any:
        """``PoolScope.get`` under this node type's name."""
        return self._scope.get(self._key(name), timeout)

    def put(self, name: str, item: Any, *, discard: bool = False) -> None:
        """``PoolScope.put`` under this node type's name."""
        self._scope.put(self._key(name), item, discard=discard)

    def pool(self, name: str, timeout: Optional[float] = None) -> Any:
        """``PoolScope.pool`` under this node type's name."""
        return self._scope.pool(self._key(name), timeout)


class ProcessApi:
    """``self.process``: the only way node code starts processes, threads and event loops."""

    def __init__(self, namespace: str = '') -> None:
        """
        Args:
            namespace: The node type's package (``nodes.<node>``): its engine pool names are its own.
        """
        self._iglobal = PoolScope(shared=False)
        self._namespace = namespace

    @property
    def iglobal(self) -> PoolScope:
        """The pools owned by this node global (closed after its ``endGlobal``)."""
        return self._iglobal

    @property
    def engine(self) -> _NodePools:
        """The pools shared by every node global of this node type on this node engine (closed at shutdown)."""
        return _NodePools(ENGINE_POOLS, self._namespace)

    def run(
        self,
        *popenargs: Any,
        input: Any = None,
        capture_output: bool = False,
        timeout: Optional[float] = None,
        check: bool = False,
        **kwargs: Any,
    ) -> subprocess.CompletedProcess:
        """``subprocess.run``, with the child charged to the current request."""
        # subprocess.run's own checks: a conflicting option is refused, never overwritten
        if input is not None:
            if kwargs.get('stdin') is not None:
                raise ValueError('stdin and input arguments may not both be used.')
            kwargs['stdin'] = subprocess.PIPE
        if capture_output:
            if kwargs.get('stdout') is not None or kwargs.get('stderr') is not None:
                raise ValueError('stdout and stderr arguments may not be used with capture_output.')
            kwargs['stdout'] = subprocess.PIPE
            kwargs['stderr'] = subprocess.PIPE
        with MeteredPopen(*popenargs, **kwargs) as process:
            try:
                stdout, stderr = process.communicate(input, timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                process.kill()
                if os.name == 'nt':
                    # Windows reads the output on threads: it is collected after the kill
                    exc.stdout, exc.stderr = process.communicate()
                else:
                    # The output so far is already on the exception; a descendant
                    # may still hold the pipe open, so only the child is waited for
                    process.wait()
                raise
            except BaseException:
                process.kill()
                raise
            returncode = process.poll()
        if check and returncode:
            raise subprocess.CalledProcessError(returncode, process.args, output=stdout, stderr=stderr)
        return subprocess.CompletedProcess(process.args, returncode, stdout, stderr)

    def popen(self, *args: Any, **kwargs: Any) -> MeteredPopen:
        """``subprocess.Popen``, with the child charged to the current request."""
        return MeteredPopen(*args, **kwargs)

    @property
    def executor(self) -> MeteredExecutor:
        """The node engine's metered thread pool."""
        return METERED_EXECUTOR

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future:
        """Run ``fn`` on the metered thread pool, charged to the current request."""
        return METERED_EXECUTOR.submit(fn, *args, **kwargs)

    def new_executor(
        self, max_workers: Optional[int] = None, thread_name_prefix: str = 'rr-process'
    ) -> MeteredExecutor:
        """
        A metered thread pool of the caller's own: its own size, shut down by the caller.

        For code that needs a bounded pool, or cancels its queued work with
        ``shutdown(cancel_futures=True)``. Each item is charged to its
        submitter's request, as on the shared pool.
        """
        return MeteredExecutor(max_workers=max_workers, thread_name_prefix=thread_name_prefix)

    def thread(
        self, fn: Callable[..., Any], *args: Any, name: Optional[str] = None, daemon: bool = True, **kwargs: Any
    ) -> threading.Thread:
        """Start a thread running ``fn``, charged to the current request."""
        started = MeteredThread(fn, args=args, kwargs=kwargs, name=name, daemon=daemon)
        started.start()
        return started

    def run_async(self, coro: Any) -> Any:
        """
        Run a coroutine to completion on the calling thread (``asyncio.run``).

        The calling thread's request step already measures the loop itself;
        ``run_in_executor(None, ...)`` and ``asyncio.to_thread`` inside it go
        to the metered thread pool.
        """

        async def main() -> Any:
            asyncio.get_running_loop().set_default_executor(_SharedExecutor())
            return await coro

        return asyncio.run(main())

    def new_event_loop(self) -> asyncio.AbstractEventLoop:
        """
        ``asyncio.new_event_loop``, with each task's steps charged to its request and the metered thread pool as the loop's default executor.

        For a long-lived loop of the node's own (a listener's connection, a
        loop other threads hand coroutines to): each step of each task is
        booked to the request current where the task was made (for
        ``run_coroutine_threadsafe``, the submitter's), even on a thread that
        never ends; its ``run_in_executor(None, ...)`` and
        ``asyncio.to_thread`` go to the metered pool, and closing the loop
        leaves the shared pool running.
        """
        return new_event_loop()

    def close(self, abandon: bool = False) -> None:
        """
        Close this node global's pools.

        Args:
            abandon: Also close the items taken with no request and still out:
                after a ``beginGlobal`` that failed, nothing will give them back.
        """
        self._iglobal.close(abandon)


_api_lock = threading.Lock()


def process_api_of(owner: Any) -> ProcessApi:
    """
    The ``ProcessApi`` of a node global, made on first use.

    Args:
        owner: The node global.

    Returns:
        Its API (one per node global).
    """
    api = owner.__dict__.get('_rr_process_api')
    if api is None:
        with _api_lock:
            api = owner.__dict__.get('_rr_process_api')
            if api is None:
                namespace = '.'.join(type(owner).__module__.split('.')[:2])
                api = owner.__dict__['_rr_process_api'] = ProcessApi(namespace)
    return api
